class_name Toast
extends PanelContainer
## UI-2: one toast or progress card in the map's bottom-right corner (docs/work-plans/ui-redesign.md §6.2 / §6.4). A message toast: severity
## icon, text ("×3" when it repeated), the fix as a button, Show problems / Show Output, close. A progress card: the job's title, its note,
## a bar, the step and the elapsed time, Cancel and Show Output; `finish()` turns it into the result toast. It closes itself when its time
## is up (never while the pointer is on it); 0 = it stays until closed. MessageCenter (ui/shell/message_center.gd) makes and stacks them.

signal closed(t: Toast)
## A button of the toast: "action" (the message's fix: `arg` = its {label, action | call}), "problems", "output", "cancel".
signal pressed_button(t: Toast, what: String, arg: Variant)

const WIDTH := 360.0
const HOLD_MS := {Messages.INFO: 4000, Messages.SUCCESS: 4000, Messages.WARNING: 8000, Messages.ERROR: 0}

var msg_id := 0  ## the message shown (repeats count up the same toast)
var job_id := 0  ## the job of a progress card
var level := Messages.INFO
var count := 1
var expires := 0  ## msec when it closes (0 = stays)
var text_label: Label
var title_label: Label
var note_label: Label
var bar: ProgressBar
var step_label: Label
var time_label: Label
var buttons: HBoxContainer
var _icon: TextureRect
var _started := 0
var _text := ""
var _running := false


func _init() -> void:
	custom_minimum_size.x = WIDTH
	mouse_filter = Control.MOUSE_FILTER_STOP
	var sb := EditorTheme.box(EditorTheme.color("header"), EditorTheme.color("border"), EditorTheme.RADIUS, 10.0, 8.0)
	sb.shadow_color = EditorTheme.color("bg", 0.6)
	sb.shadow_size = 6
	add_theme_stylebox_override("panel", sb)
	var col := VBoxContainer.new()
	col.add_theme_constant_override("separation", 4)
	add_child(col)
	var head := HBoxContainer.new()
	head.add_theme_constant_override("separation", 6)
	col.add_child(head)
	_icon = TextureRect.new()
	_icon.stretch_mode = TextureRect.STRETCH_KEEP_CENTERED
	_icon.size_flags_vertical = Control.SIZE_SHRINK_BEGIN
	head.add_child(_icon)
	var texts := VBoxContainer.new()
	texts.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	texts.add_theme_constant_override("separation", 2)
	head.add_child(texts)
	title_label = Label.new()
	title_label.name = "title"
	title_label.theme_type_variation = "TitleLabel"
	title_label.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	title_label.clip_text = true
	title_label.visible = false
	texts.add_child(title_label)
	text_label = Label.new()
	text_label.name = "text"
	text_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	text_label.custom_minimum_size.x = WIDTH - 80.0
	text_label.max_lines_visible = 6
	text_label.mouse_filter = Control.MOUSE_FILTER_PASS
	texts.add_child(text_label)
	note_label = Label.new()
	note_label.name = "note"
	note_label.theme_type_variation = "DimLabel"
	note_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	note_label.custom_minimum_size.x = WIDTH - 80.0
	note_label.max_lines_visible = 3
	note_label.visible = false
	texts.add_child(note_label)
	var close := Button.new()
	close.name = "close"
	close.theme_type_variation = "FlatButton"
	close.icon = EditorIcons.icon("close", EditorIcons.SIZE_SMALL)
	close.tooltip_text = "Close"
	close.focus_mode = Control.FOCUS_NONE
	close.size_flags_vertical = Control.SIZE_SHRINK_BEGIN
	close.pressed.connect(dismiss)
	head.add_child(close)
	var prow := HBoxContainer.new()
	prow.name = "progress"
	prow.visible = false
	col.add_child(prow)
	bar = ProgressBar.new()
	bar.custom_minimum_size = Vector2(120, 8)
	bar.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	bar.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	bar.max_value = 1.0
	bar.step = 0.001
	bar.show_percentage = false
	prow.add_child(bar)
	time_label = Label.new()
	time_label.theme_type_variation = "SmallLabel"
	prow.add_child(time_label)
	step_label = Label.new()
	step_label.name = "step"
	step_label.theme_type_variation = "SmallLabel"
	step_label.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	step_label.clip_text = true
	step_label.visible = false
	col.add_child(step_label)
	buttons = HBoxContainer.new()
	buttons.name = "buttons"
	buttons.alignment = BoxContainer.ALIGNMENT_END
	col.add_child(buttons)
	mouse_entered.connect(func() -> void: set_meta("hover", true))
	mouse_exited.connect(func() -> void: set_meta("hover", false))


## A message toast. `extra` = the buttons beyond the message's own fix: ["problems", "output"].
func show_message(m: Dictionary, extra: Array = []) -> void:
	msg_id = int(m["id"])
	level = int(m["level"])
	count = int(m.get("count", 1))
	_running = false
	_text = str(m["text"])
	_set_level(level)
	_render_text()
	title_label.visible = false
	note_label.visible = false
	_child_named("progress").visible = false
	step_label.visible = false
	_set_buttons(m.get("action", {}), extra)
	_hold()


## The same message again within a few seconds: "×n", and its time starts over.
func repeat(n: int) -> void:
	count = n
	_render_text()
	_hold()


## A progress card for a running job (call again with the job's new fields).
func show_job(j: Dictionary) -> void:
	job_id = int(j["id"])
	if not _running:
		_running = true
		_started = int(j.get("started", Time.get_ticks_msec()))
		level = Messages.INFO
		_icon.texture = EditorIcons.icon("reload", EditorIcons.SIZE_SMALL, EditorTheme.color("accent"))
		title_label.visible = true
		_child_named("progress").visible = true
		var b: Array = []
		if (j.get("cancel", Callable()) as Callable).is_valid():
			b.append("cancel")
		if bool(j.get("output", true)):
			b.append("output")
		_set_buttons({}, b)
		expires = 0
		set_process(true)
	title_label.text = str(j.get("title", ""))
	title_label.tooltip_text = title_label.text
	var note := str(j.get("note", ""))
	note_label.text = note
	note_label.visible = note != ""
	_text = "You can keep editing."
	_render_text()
	var p := float(j.get("progress", -1.0))
	bar.indeterminate = p < 0.0
	if p >= 0.0:
		bar.value = p
	step_label.text = str(j.get("step", ""))
	step_label.tooltip_text = step_label.text
	step_label.visible = step_label.text != ""
	_tick()


## The job ended: the card shows the result (level, text) with its fix and Show problems / Output.
func finish(j: Dictionary, extra: Array = []) -> void:
	_running = false
	level = int(j.get("level", Messages.INFO))
	_set_level(level)
	_child_named("progress").visible = false
	step_label.visible = false
	note_label.visible = false
	title_label.visible = true
	title_label.text = str(j.get("title", ""))
	_text = str(j.get("text", ""))
	if _text == "":
		_text = "Done" if level == Messages.SUCCESS else "Stopped"
	count = 1
	_render_text()
	var action: Dictionary = j.get("action", {})
	_set_buttons(action, extra)
	if bool(action.get("stays", false)):  # its button is what the job was for, and it can end while nobody is looking
		expires = 0
		set_process(false)
	else:
		_hold()


func is_running() -> bool:
	return _running


func message_text() -> String:
	return text_label.text


## The button ids shown now ("action", "problems", "output", "cancel").
func button_ids() -> Array:
	var out: Array = []
	for b: Node in buttons.get_children():
		if not b.is_queued_for_deletion():
			out.append(str(b.get_meta("what", "")))
	return out


func press(what: String) -> void:
	for b: Node in buttons.get_children():
		if str(b.get_meta("what", "")) == what and not b.is_queued_for_deletion():
			(b as Button).pressed.emit()
			return


func dismiss() -> void:
	closed.emit(self)


func _set_level(l: int) -> void:
	var id: String = ["info", "success", "warning", "error"][l]
	var tok: String = ["accent", "ok", "warn", "error"][l]
	_icon.texture = EditorIcons.icon(id, EditorIcons.SIZE_SMALL, EditorTheme.color(tok))
	_icon.tooltip_text = Messages.level_name(l).capitalize()


func _render_text() -> void:
	text_label.text = _text + ("  ×%d" % count if count > 1 else "")
	tooltip_text = _text


func _hold() -> void:
	var ms: int = HOLD_MS.get(level, 0)
	expires = Time.get_ticks_msec() + ms if ms > 0 else 0
	set_process(expires > 0)


func _set_buttons(action: Dictionary, extra: Array) -> void:
	for c in buttons.get_children():
		buttons.remove_child(c)
		c.queue_free()
	if not action.is_empty() and str(action.get("label", "")) != "":
		_add_button("action", str(action["label"]), action)
	var names := {"problems": "Show problems", "output": "Show Output", "cancel": "Cancel"}
	for w: String in extra:
		_add_button(w, names[w], null)
	buttons.visible = buttons.get_child_count() > 0


func _add_button(what: String, label: String, arg: Variant) -> void:
	var b := Button.new()
	b.text = label
	b.set_meta("what", what)
	b.focus_mode = Control.FOCUS_NONE
	b.theme_type_variation = "FlatButton" if what != "action" else ""
	b.pressed.connect(func() -> void: pressed_button.emit(self, what, arg))
	buttons.add_child(b)


func _child_named(n: String) -> Control:
	return find_child(n, true, false) as Control


func _tick() -> void:
	if _running:
		time_label.text = BuildLog.format_clock((Time.get_ticks_msec() - _started) / 1000.0)


func _process(_dt: float) -> void:
	if _running:
		_tick()
		return
	if expires > 0 and Time.get_ticks_msec() >= expires and not bool(get_meta("hover", false)):
		expires = 0
		set_process(false)
		closed.emit(self)
