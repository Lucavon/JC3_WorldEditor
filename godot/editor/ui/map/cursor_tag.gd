class_name CursorTag
extends PanelContainer
## PN: the brush cursor's value tag (guidelines §1.3: the one text that may follow the cursor): a short line on a dark plate, centred
## under the brush circle, for what the user has to know while they aim, e.g. "No effect here: too steep". Never takes the mouse. The
## tool shows it from its draw() and hides it when there is nothing to say; one per map, made on first use.

var label: Label
var _warn := false


## The tag of `map` says `text` centred under screen point `at`; "" hides it. warn = amber, else a plain hint.
static func put(map: MapView, at: Vector2, text: String, warn := true) -> void:
	var t: CursorTag = map.get_meta("cursor_tag") if map.has_meta("cursor_tag") else null
	if text == "":
		if t != null:
			t.visible = false
		return
	if t == null:
		t = CursorTag.new()
		map.add_child(t)
		map.set_meta("cursor_tag", t)
	t._colour(warn)
	if t.label.text != text:
		t.label.text = text
		t.reset_size()
	var sz := t.get_combined_minimum_size()
	t.position = Vector2(clampf(at.x - sz.x / 2.0, 4.0, maxf(4.0, map.size.x - sz.x - 4.0)), clampf(at.y, 4.0, maxf(4.0, map.size.y - sz.y - 4.0)))
	t.visible = true


func _init() -> void:
	name = "cursor_tag"
	mouse_filter = Control.MOUSE_FILTER_IGNORE
	z_index = 19  # under the callout
	label = Label.new()
	label.mouse_filter = Control.MOUSE_FILTER_IGNORE
	label.add_theme_font_size_override("font_size", EditorTheme.FONT_MIN)
	add_child(label)
	_colour(true)


func _colour(warn: bool) -> void:
	if warn == _warn:
		return
	_warn = warn
	add_theme_stylebox_override("panel", EditorTheme.box(EditorTheme.color("header", 0.92), EditorTheme.color("warn" if warn else "border"), EditorTheme.RADIUS, 8.0, 3.0))
	label.add_theme_color_override("font_color", EditorTheme.color("warn" if warn else "text"))
