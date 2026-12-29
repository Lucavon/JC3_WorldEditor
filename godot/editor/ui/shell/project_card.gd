class_name ProjectCard
extends Button
## PL: one project in the project list: the picture of its islands, its name, whether it is in the game, its size and when it was saved.
## Pressed = selected (the list puts all cards into one ButtonGroup). Knows nothing but its entry (ProjectCatalog).

var entry: Dictionary = {}
var picture: TextureRect
var note: Label  ## why there is no picture (yet)


func setup(e: Dictionary, is_open: bool) -> void:
	entry = e
	name = str(e["name"]).validate_node_name()
	toggle_mode = true
	theme_type_variation = "FlatButton"
	custom_minimum_size = ProjectList.PIC + Vector2(12, 56)
	tooltip_text = e["path"] if e["path"] != "" else "In the game, without a project on this list"
	var v := VBoxContainer.new()
	v.mouse_filter = Control.MOUSE_FILTER_IGNORE
	v.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT, Control.PRESET_MODE_MINSIZE, 6)
	v.add_theme_constant_override("separation", 2)
	add_child(v)
	picture = picture_rect(ProjectList.PIC)
	v.add_child(picture)
	note = Label.new()
	note.theme_type_variation = "SmallLabel"
	note.set_anchors_and_offsets_preset(Control.PRESET_BOTTOM_WIDE)
	note.grow_vertical = Control.GROW_DIRECTION_BEGIN
	note.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	note.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	note.mouse_filter = Control.MOUSE_FILTER_IGNORE
	picture.add_child(note)
	var top := HBoxContainer.new()
	top.mouse_filter = Control.MOUSE_FILTER_IGNORE
	v.add_child(top)
	top.add_child(_text(e["name"], "Label", true))
	if is_open:
		top.add_child(_text("Open now", "SmallLabel", false, "accent"))
	elif e["example"]:
		top.add_child(_text("Example", "SmallLabel", false))
	var facts := HBoxContainer.new()
	facts.mouse_filter = Control.MOUSE_FILTER_IGNORE
	v.add_child(facts)
	if e["state"] != ProjectCatalog.OUT:
		facts.add_child(_text("● " + ("In the game" if e["state"] == ProjectCatalog.IN_GAME else "Changed since"), "SmallLabel", false,
			ProjectList.STATE_COLORS[e["state"]]))
	facts.add_child(_text(" · ".join([ProjectCatalog.size_text(e), ProjectCatalog.time_text(e["saved"])].filter(
		func(s: String) -> bool: return s != "")), "SmallLabel", true))


func set_picture(tex: Texture2D, why: String) -> void:
	show_picture(picture, tex, 48)
	note.text = "" if tex != null else why


static func _text(text: String, variation: String, wide: bool, color: String = "") -> Label:
	var l := Label.new()
	l.text = text
	l.theme_type_variation = variation
	l.mouse_filter = Control.MOUSE_FILTER_IGNORE
	if wide:
		l.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		l.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	if color != "":
		l.add_theme_color_override("font_color", EditorTheme.color(color))
	return l


static func picture_rect(px: Vector2) -> TextureRect:
	var r := TextureRect.new()
	r.custom_minimum_size = px
	r.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	r.texture_filter = CanvasItem.TEXTURE_FILTER_LINEAR_WITH_MIPMAPS
	r.mouse_filter = Control.MOUSE_FILTER_IGNORE
	return r


## The picture, or a faint island sign of `icon_px` while there is none.
static func show_picture(r: TextureRect, tex: Texture2D, icon_px: int) -> void:
	r.texture = tex if tex != null else EditorIcons.icon("k_layer", icon_px, EditorTheme.color("faint"))
	r.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED if tex != null else TextureRect.STRETCH_KEEP_CENTERED
