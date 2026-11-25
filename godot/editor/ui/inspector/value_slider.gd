class_name ValueSlider
extends Control
## UI-3: a number field drawn as a filled bar with its value in it ("83 m", "50 %"), the way UE / Blender / Godot's own inspector show
## ranged numbers (mockup 02). Drag on it sets the value by position (logarithmic with `exp`); a click without dragging types a value
## (Enter applies, Esc cancels). `compact` draws the label inside on the left ("Size 83 m") for the collapsed settings bar.
## Emits `value_changed(v)` for user edits only, never for set_value().
## UF-1: min_value..max_value is what the bar spans, not a limit: a typed value may lie past it (the bar stays full). Only `limits` (a number def: NumberLimits)
## can refuse one (`refused(text)`); past its min / max the value is drawn amber with a warning sign. The number looks typeable under the mouse.

signal value_changed(v: float)
signal refused(text: String)

const DRAG_PX := 3.0

var min_value := 0.0
var max_value := 1.0
var step := 0.01
var exp_edit := false
var percent := false  ## 0..1 shown as 0..100 %
var unit := ""
var compact_label := ""  ## drawn inside on the left when not empty
var editable := true
var value := 0.0
var limits := {}  ## the number def (min, max, hard_min, hard_max, limit, unit, percent); {} = nothing refused, nothing warned
var _hover := false
var _press := Vector2.ZERO
var _pressed := false
var _dragging := false
var _edit: LineEdit


func _init() -> void:
	custom_minimum_size = Vector2(60, EditorTheme.ROW)
	focus_mode = Control.FOCUS_CLICK
	mouse_default_cursor_shape = Control.CURSOR_HSIZE
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	mouse_entered.connect(func() -> void:
		_hover = true
		queue_redraw())
	mouse_exited.connect(func() -> void:
		_hover = false
		queue_redraw())


func set_value_no_signal(v: float) -> void:
	value = v
	queue_redraw()


## Is the value past the known-good range (drawn amber)?
func is_past_limit() -> bool:
	return not limits.is_empty() and NumberLimits.past_limit(limits, value)


## The box the number is drawn in: a click there types (the whole bar does, this is what shows it).
func _number_rect() -> Rect2:
	var font := get_theme_font("font", "Label")
	var fs := get_theme_font_size("font_size", "Label")
	var w := font.get_string_size(_shown_text(), HORIZONTAL_ALIGNMENT_LEFT, -1, fs).x + 12.0
	return Rect2(maxf(0.0, size.x - w - 2.0), 2.0, minf(w, size.x), maxf(size.y - 4.0, 0.0))


func _shown_text() -> String:
	return ("⚠ " if is_past_limit() else "") + text()


func _get_cursor_shape(at_position: Vector2) -> Control.CursorShape:
	return Control.CURSOR_IBEAM if _number_rect().has_point(at_position) else Control.CURSOR_HSIZE


## The value as shown ("83 m", "50 %").
func text() -> String:
	if percent:
		return "%d %%" % roundi(value * 100.0)
	var v := snappedf(value, maxf(step, 0.01)) if not (exp_edit and absf(value) >= 10.0) else roundf(value)
	var s := str(roundi(v)) if is_equal_approx(v, roundf(v)) else String.num(v, 2)  # "64 m", "0.5 m", never "64.0 m"
	return s + (" " + unit if unit != "" else "")


func _clamp(v: float) -> float:
	v = clampf(v, min_value, max_value)
	if step > 0.0 and not exp_edit:
		v = snappedf(v, step)
	return v


func _ratio() -> float:
	if max_value <= min_value:
		return 0.0
	if exp_edit and min_value > 0.0:
		return clampf(log(value / min_value) / log(max_value / min_value), 0.0, 1.0)
	return clampf((value - min_value) / (max_value - min_value), 0.0, 1.0)


func _value_at(x: float) -> float:
	var t := clampf(x / maxf(size.x, 1.0), 0.0, 1.0)
	if exp_edit and min_value > 0.0:
		var v := min_value * pow(max_value / min_value, t)
		return snappedf(v, 1.0) if v >= 10.0 else snappedf(v, 0.1)
	return min_value + t * (max_value - min_value)


func _draw() -> void:
	var r := Rect2(Vector2.ZERO, size)
	var bg := get_theme_stylebox("normal", "LineEdit")
	draw_style_box(bg, r)
	var fill := r.grow(-1.0)
	fill.size.x = maxf(0.0, fill.size.x * _ratio())
	if fill.size.x > 0.0:
		var sb := StyleBoxFlat.new()
		sb.bg_color = EditorTheme.color("accent", 0.42 if editable else 0.18)
		sb.set_corner_radius_all(EditorTheme.RADIUS - 1)
		draw_style_box(sb, fill)
	var font := get_theme_font("font", "Label")
	var fs := get_theme_font_size("font_size", "Label")
	var col := EditorTheme.color("warn") if is_past_limit() else (EditorTheme.color("text") if editable else EditorTheme.color("faint"))
	var base := (size.y + font.get_ascent(fs) - font.get_descent(fs)) * 0.5
	var t := _shown_text()
	if _hover and editable:
		draw_rect(_number_rect(), EditorTheme.color("dim"), false, 1.0)
	var tw := font.get_string_size(t, HORIZONTAL_ALIGNMENT_LEFT, -1, fs).x
	if compact_label != "":
		draw_string(font, Vector2(8, base), compact_label, HORIZONTAL_ALIGNMENT_LEFT, maxf(0.0, size.x - tw - 20), fs, EditorTheme.color("dim"))
	draw_string(font, Vector2(maxf(4.0, size.x - tw - 8), base), t, HORIZONTAL_ALIGNMENT_LEFT, -1, fs, col)


func _gui_input(event: InputEvent) -> void:
	if not editable:
		return
	if event is InputEventMouseButton and event.button_index == MOUSE_BUTTON_LEFT:
		if event.pressed:
			_pressed = true
			_dragging = false
			_press = event.position
			accept_event()
		elif _pressed:
			_pressed = false
			if not _dragging:
				_start_edit()
			_dragging = false
			accept_event()
	elif event is InputEventMouseMotion and _pressed:
		if not _dragging and event.position.distance_to(_press) >= DRAG_PX:
			_dragging = true
		if _dragging:
			var v := _clamp(_value_at(event.position.x))
			if not is_equal_approx(v, value):
				value = v
				queue_redraw()
				value_changed.emit(value)
			accept_event()


func _start_edit() -> void:
	if _edit == null:
		_edit = LineEdit.new()
		_edit.set_anchors_preset(Control.PRESET_FULL_RECT)
		_edit.text_submitted.connect(func(_t: String) -> void: _end_edit(true))
		_edit.focus_exited.connect(func() -> void: _end_edit(true))
		_edit.gui_input.connect(func(e: InputEvent) -> void:
			if e is InputEventKey and e.pressed and e.keycode == KEY_ESCAPE:
				_end_edit(false)
				_edit.accept_event())
		add_child(_edit)
	_edit.text = str(roundi(value * 100.0)) if percent else String.num(snappedf(value, maxf(step, 0.01)))
	_edit.visible = true
	_edit.grab_focus()
	_edit.select_all()


func _end_edit(apply: bool) -> void:
	if _edit == null or not _edit.visible:
		return
	_edit.visible = false
	if not apply:
		return
	var t := _edit.text.strip_edges().replace("%", "").replace(unit, "").strip_edges().replace(",", ".")
	if not t.is_valid_float():
		return
	var v := float(t) / 100.0 if percent else float(t)
	if not limits.is_empty() and NumberLimits.impossible(limits, v):
		refused.emit(NumberLimits.note(limits, v)["text"])
		return
	if step >= 1.0 and not exp_edit:  # a whole-number field stays whole; everything else keeps what was typed
		v = roundf(v)
	if not is_equal_approx(v, value):
		value = v
		queue_redraw()
		value_changed.emit(value)
