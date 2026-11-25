class_name StartScreen
extends AcceptDialog
## UI-12 (plan §11.4): the start screen, shown when there is no project to open (and from File > Start screen...): New island, Open
## project, Handbook on the left, the recent projects as cards with a map thumbnail on the right (RecentProjects.thumbnail: the map
## as last saved, else the island's heightmap). Each button runs the same action as the File / Help menus.

const THUMB := Vector2i(176, 112)
const MAX_CARDS := 6

var ctx: EditorContext
var open_recent := Callable()  ## (path) -> opens that project
var cards: GridContainer
var empty_label: Label


func setup(p_ctx: EditorContext, p_open_recent: Callable) -> void:
	ctx = p_ctx
	open_recent = p_open_recent
	title = "JC3 Map Editor"
	ok_button_text = "Close"
	wrap_controls = false  # sized in open(): autowrapped text must not grow the window
	var cols := HBoxContainer.new()
	cols.add_theme_constant_override("separation", 24)
	add_child(cols)
	var left := VBoxContainer.new()
	left.custom_minimum_size.x = 220
	left.add_theme_constant_override("separation", 8)
	cols.add_child(left)
	var head := Label.new()
	head.text = "Make your own island"
	head.theme_type_variation = "TitleLabel"
	left.add_child(head)
	var sub := Label.new()
	sub.text = "Shape it, paint it, place houses and roads, then play it in Just Cause 3."
	sub.theme_type_variation = "DimLabel"
	sub.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	sub.custom_minimum_size.x = 220
	left.add_child(sub)
	for a: Array in [["file.new", "New island...", "add"], ["file.open", "Open project...", "folder"], ["help.handbook", "Handbook", "help"]]:
		var b := Button.new()
		b.name = str(a[0]).replace(".", "_")
		b.set_meta("action", a[0])
		b.text = a[1]
		b.icon = EditorIcons.icon(a[2])
		b.alignment = HORIZONTAL_ALIGNMENT_LEFT
		b.tooltip_text = ctx.actions.tooltip(a[0]) if ctx.actions.has_handler(a[0]) else ""
		if a[0] == "file.new":  # the first step on a first run: focused
			b.ready.connect(b.grab_focus)
		var act: String = a[0]
		b.pressed.connect(func() -> void:
			hide()
			ctx.actions.run(act))
		left.add_child(b)
	var right := VBoxContainer.new()
	right.add_theme_constant_override("separation", 8)
	cols.add_child(right)
	var rl := Label.new()
	rl.text = "Recent"
	rl.theme_type_variation = "TitleLabel"
	right.add_child(rl)
	empty_label = Label.new()
	empty_label.text = "No projects yet: start with New island."
	empty_label.theme_type_variation = "DimLabel"
	right.add_child(empty_label)
	cards = GridContainer.new()
	cards.name = "recent"
	cards.columns = 3
	cards.add_theme_constant_override("h_separation", 10)
	cards.add_theme_constant_override("v_separation", 10)
	right.add_child(cards)


## Rebuilds the cards from the recent list and shows the screen.
func open(recent: Array) -> void:
	fill(recent)
	popup_centered(Vector2i(760, 420))


func fill(recent: Array) -> void:
	for c in cards.get_children():
		cards.remove_child(c)
		c.queue_free()
	var list := recent.slice(0, MAX_CARDS)
	empty_label.visible = list.is_empty()
	cards.columns = clampi(list.size(), 1, 3)
	for p: String in list:
		cards.add_child(_card(p))


func _card(path: String) -> Button:
	var b := Button.new()
	b.name = path.get_file().get_basename()
	b.custom_minimum_size = Vector2(THUMB.x + 12, THUMB.y + 52)
	b.tooltip_text = path
	b.theme_type_variation = "FlatButton"
	var v := VBoxContainer.new()
	v.mouse_filter = Control.MOUSE_FILTER_IGNORE
	v.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT, Control.PRESET_MODE_MINSIZE, 6)
	b.add_child(v)
	var tr := TextureRect.new()
	tr.name = "thumb"
	tr.custom_minimum_size = THUMB
	tr.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	tr.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_COVERED
	tr.mouse_filter = Control.MOUSE_FILTER_IGNORE
	var img := RecentProjects.thumbnail(path, THUMB)
	tr.texture = ImageTexture.create_from_image(img) if img != null else EditorIcons.icon("k_layer", 48)
	if img == null:
		tr.stretch_mode = TextureRect.STRETCH_KEEP_CENTERED
	v.add_child(tr)
	var n := Label.new()
	n.text = path.get_file().get_basename()
	n.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	n.custom_minimum_size.x = THUMB.x
	n.mouse_filter = Control.MOUSE_FILTER_IGNORE
	v.add_child(n)
	b.pressed.connect(func() -> void:
		hide()
		open_recent.call(path))
	return b
