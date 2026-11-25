class_name EmptyProjectCard
extends PanelContainer
## UI-12 (plan §11.4, mockup 11): the card in the middle of the map of a project that has nothing on it yet: what it is (name, size,
## base shape) and the four first steps, each a button running the same action as the toolbar (Terrain, Paint, Objects, Play).
## It goes away after the first edit (any undo step) or with its close button, and does not come back for that project.

const STEPS := [
	["mode.terrain", "Shape the ground", "Terrain"],
	["mode.paint", "Paint ground and forest", "Paint"],
	["mode.objects", "Place houses, roads, a car park", "Objects"],
	["game.play", "See it in the game", "Play"],
]

var ctx: EditorContext
var rows: VBoxContainer
var subtitle: Label


## A project "without edits": only layers, no entity of its own.
static func wanted(doc: Document) -> bool:
	for id: String in doc.entities:
		if doc.get_entity(id).kind != "layer":
			return false
	return not doc.entities.is_empty()


func setup(p_ctx: EditorContext, about: String) -> void:
	ctx = p_ctx
	name = "empty_project_card"
	mouse_filter = Control.MOUSE_FILTER_STOP
	var sb := StyleBoxFlat.new()
	sb.bg_color = EditorTheme.color("panel")
	sb.border_color = EditorTheme.color("border")
	sb.set_border_width_all(1)
	sb.set_corner_radius_all(8)
	sb.set_content_margin_all(16)
	add_theme_stylebox_override("panel", sb)
	var v := VBoxContainer.new()
	v.add_theme_constant_override("separation", 8)
	add_child(v)
	var head := HBoxContainer.new()
	v.add_child(head)
	var t := Label.new()
	t.text = "Your new island"
	t.theme_type_variation = "TitleLabel"
	t.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	head.add_child(t)
	var close := Button.new()
	close.name = "close"
	close.flat = true
	close.icon = EditorIcons.icon("close", EditorIcons.SIZE_SMALL)
	close.tooltip_text = "Hide this card"
	close.pressed.connect(dismiss)
	head.add_child(close)
	subtitle = Label.new()
	subtitle.text = about
	subtitle.theme_type_variation = "DimLabel"
	v.add_child(subtitle)
	rows = VBoxContainer.new()
	rows.add_theme_constant_override("separation", 6)
	v.add_child(rows)
	for i in STEPS.size():
		rows.add_child(_row(i + 1, STEPS[i]))
	var foot := Label.new()
	foot.text = "This card goes away after your first edit. Help > Handbook explains every step."
	foot.theme_type_variation = "SmallLabel"
	foot.add_theme_color_override("font_color", EditorTheme.color("dim"))
	v.add_child(foot)
	ctx.doc.bus.undo_changed.connect(func(_s: String) -> void: dismiss())
	ctx.doc.bus.entity_added.connect(func(_i: String) -> void: dismiss())


func _row(n: int, step: Array) -> HBoxContainer:
	var h := HBoxContainer.new()
	h.name = "step_%d" % n
	h.add_theme_constant_override("separation", 10)
	var num := Label.new()
	num.text = str(n)
	num.custom_minimum_size = Vector2(24, 24)
	num.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	num.add_theme_color_override("font_color", EditorTheme.color("accent"))
	h.add_child(num)
	var txt := VBoxContainer.new()
	txt.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	txt.add_theme_constant_override("separation", 0)
	h.add_child(txt)
	var l := Label.new()
	l.text = step[1]
	txt.add_child(l)
	var k := Label.new()
	k.text = ctx.shortcuts.key_text(step[0]) if ctx.shortcuts != null and ctx.shortcuts.has_action(step[0]) else ""
	k.theme_type_variation = "SmallLabel"
	k.add_theme_color_override("font_color", EditorTheme.color("dim"))
	txt.add_child(k)
	var b := Button.new()
	b.name = "go"
	b.text = step[2]
	b.custom_minimum_size.x = 84
	b.icon = EditorIcons.icon("play", EditorIcons.SIZE_SMALL) if step[0] == "game.play" else null
	b.tooltip_text = ctx.actions.tooltip(step[0]) if ctx.actions.has_handler(step[0]) else ""
	var act: String = step[0]
	b.pressed.connect(func() -> void: ctx.actions.run(act))
	h.add_child(b)
	return h


func dismiss() -> void:
	if is_queued_for_deletion():
		return
	if ctx != null and ctx.modes != null:
		ctx.modes.set_flag("empty_card_seen", true)
	queue_free()
