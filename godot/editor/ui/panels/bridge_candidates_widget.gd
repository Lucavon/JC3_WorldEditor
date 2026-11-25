extends VBoxContainer
## UI-6: the `bridge_candidates` widget of the Bridge tool (plan §5.3; InspectorWidgets contract): the vanilla bridges that span the gap
## between the two banks, shortest first ("+N m" = how much longer the clear span is; red pins = pillar feet the ground cannot meet). A row
## press places that bridge; pointing at a row previews it on the map. It was a panel floating over the map. The def carries the tool's
## callbacks: `rows` () -> [{text, red: bool, tooltip}], `choose` (index), `hover` (index), `title` () -> text.

signal edited(value)

var def: Dictionary
var title: Label
var rows: VBoxContainer


func _init(p_def: Dictionary) -> void:
	def = p_def
	name = "bridge_choices"
	title = Label.new()
	title.theme_type_variation = "DimLabel"
	title.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	title.custom_minimum_size.x = 120
	add_child(title)
	rows = VBoxContainer.new()
	rows.add_theme_constant_override("separation", 0)
	add_child(rows)


func set_value(_v) -> void:
	for c in rows.get_children():
		rows.remove_child(c)
		c.queue_free()
	var tcb: Callable = def.get("title", Callable())
	title.text = str(tcb.call()) if tcb.is_valid() else ""
	var rcb: Callable = def.get("rows", Callable())
	var list: Array = rcb.call() if rcb.is_valid() else []
	for i in list.size():
		var r: Dictionary = list[i]
		var b := Button.new()
		b.name = "row_%d" % i
		b.theme_type_variation = "FlatButton"
		b.alignment = HORIZONTAL_ALIGNMENT_LEFT
		b.clip_text = true
		b.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		b.text = str(r["text"])
		b.tooltip_text = str(r.get("tooltip", ""))
		if bool(r.get("red", false)):
			b.add_theme_color_override("font_color", EditorTheme.color("warn"))
		var idx := i
		b.pressed.connect(func() -> void:
			var cb: Callable = def.get("choose", Callable())
			if cb.is_valid():
				cb.call(idx))
		b.mouse_entered.connect(func() -> void:
			var cb: Callable = def.get("hover", Callable())
			if cb.is_valid():
				cb.call(idx))
		rows.add_child(b)
