class_name ActionPopover
extends PopupPanel
## UI-8b: a popover whose rows each show one action (plan §4.11, mockups 07 / 08: Level design ▾, Live ▾, Game camera ▾). A toggle action
## is a switch with its label and an optional dim note under it; a plain action is a flat row with its key at the right; a choice is a
## segmented row of toggle actions (one icon each); a state line is text (and a colour token) from a Callable, with an optional fix
## action as a button. Every row reads its action when the popover opens and whenever the actions notify: check mark, greyed with the
## reason as tooltip. A click runs the action, so menus, keys, F3 and the popover always agree (menus are indexes of the same actions).
## Add it as a child of the Control that opens it (a theme only reaches a popup through Controls / Windows, not through a plain Node).

var actions: Actions
var box: VBoxContainer
var _rows: Array = []  ## {kind, action, control, note (Label), note_cb, ...}
var _width := 320.0


func setup(p_actions: Actions, width: float = 320.0) -> void:
	actions = p_actions
	_width = width
	var m := MarginContainer.new()
	for side: String in ["left", "right", "top", "bottom"]:
		m.add_theme_constant_override("margin_" + side, 6)
	add_child(m)
	box = VBoxContainer.new()
	box.custom_minimum_size.x = width
	box.add_theme_constant_override("separation", 2)
	m.add_child(box)
	actions.changed.connect(func() -> void:
		if visible:
			refresh())
	about_to_popup.connect(refresh)


func add_title(text: String) -> Label:
	var l := Label.new()
	l.text = text
	l.theme_type_variation = "SectionHeader"
	box.add_child(l)
	return l


func add_separator() -> void:
	box.add_child(HSeparator.new())


## A switch for a toggle action; `note` = a fixed dim line under it, or a Callable that returns it ("" hides it).
func add_switch(action: String, note: Variant = "") -> CheckButton:
	var cb := CheckButton.new()
	cb.text = actions.label(action)
	cb.focus_mode = Control.FOCUS_NONE
	cb.set_meta("action", action)
	cb.pressed.connect(func() -> void:
		actions.run(action)
		refresh())
	box.add_child(cb)
	_rows.append({"kind": "switch", "action": action, "control": cb, "note": _note(note), "note_cb": note})
	return cb


## A flat row that runs a plain action, its key at the right.
func add_action(action: String, note: Variant = "") -> Button:
	var row := HBoxContainer.new()
	var b := Button.new()
	b.theme_type_variation = "FlatButton"
	b.text = actions.label(action)
	b.alignment = HORIZONTAL_ALIGNMENT_LEFT
	b.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	b.focus_mode = Control.FOCUS_NONE
	b.set_meta("action", action)
	b.pressed.connect(func() -> void:
		if actions.run(action):
			hide())
	row.add_child(b)
	var k := Label.new()
	k.theme_type_variation = "DimLabel"
	k.text = actions.key(action)
	row.add_child(k)
	box.add_child(row)
	_rows.append({"kind": "action", "action": action, "control": b, "key": k, "note": _note(note), "note_cb": note})
	return b


## A labelled segmented row: one toggle icon per action (the checked one is pressed).
func add_choice(label: String, acts: Array, icons: Array = []) -> HBoxContainer:
	var row := HBoxContainer.new()
	var l := Label.new()
	l.text = label
	l.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	row.add_child(l)
	for i in acts.size():
		var a: String = acts[i]
		var b := Button.new()
		b.toggle_mode = true
		b.focus_mode = Control.FOCUS_NONE
		b.theme_type_variation = "ToolButton"
		if i < icons.size() and str(icons[i]) != "":
			b.icon = EditorIcons.icon(str(icons[i]), EditorIcons.SIZE_SMALL)
		else:
			b.text = actions.label(a)
		b.set_meta("action", a)
		b.pressed.connect(func() -> void:
			actions.run(a)
			refresh())
		row.add_child(b)
		_rows.append({"kind": "choice", "action": a, "control": b, "note": null, "note_cb": ""})
	box.add_child(row)
	return row


## A state line: text_cb() -> String ("" hides it), token_cb() -> colour token; `fix` = an action shown as a button while available; tip_cb() -> String = the line's tooltip.
func add_line(text_cb: Callable, token_cb: Callable = Callable(), fix: String = "", tip_cb: Callable = Callable()) -> Label:
	var row := HBoxContainer.new()
	var l := Label.new()
	l.theme_type_variation = "SmallLabel"
	l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	l.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	l.custom_minimum_size.x = _width - (120.0 if fix != "" else 0.0)  # a wrapping label needs a width, or its height runs away
	l.mouse_filter = Control.MOUSE_FILTER_PASS
	row.add_child(l)
	var b: Button = null
	if fix != "":
		b = Button.new()
		b.text = actions.label(fix)
		b.focus_mode = Control.FOCUS_NONE
		b.set_meta("action", fix)
		b.pressed.connect(func() -> void:
			actions.run(fix)
			refresh())
		row.add_child(b)
	box.add_child(row)
	_rows.append({"kind": "line", "action": fix, "control": b, "label": l, "row": row, "text_cb": text_cb, "token_cb": token_cb, "tip_cb": tip_cb, "note": null,
		"note_cb": ""})
	return l


## Any control with a label in front (a value slider).
func add_control(label: String, c: Control) -> Control:
	var row := HBoxContainer.new()
	if label != "":
		var l := Label.new()
		l.text = label
		l.custom_minimum_size.x = 110
		row.add_child(l)
	c.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	row.add_child(c)
	box.add_child(row)
	return c


func _note(note: Variant) -> Label:
	if not (note is Callable) and str(note) == "":
		return null
	var l := Label.new()
	l.theme_type_variation = "SmallLabel"
	l.add_theme_color_override("font_color", EditorTheme.color("dim"))
	l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	l.custom_minimum_size.x = _width
	box.add_child(l)
	return l


## Every row reads its action (and its note / state callables) again.
func refresh() -> void:
	for r: Dictionary in _rows:
		var act: String = r["action"]
		var c: Control = r["control"]
		if c != null and act != "":
			var a := actions.available(act)
			(c as BaseButton).disabled = not a["ok"]
			c.tooltip_text = actions.tooltip(act)
			if r["kind"] in ["switch", "choice"]:
				(c as BaseButton).set_pressed_no_signal(actions.checked(act))
			if r["kind"] == "action":
				(r["key"] as Label).text = actions.key(act)
			if r["kind"] == "line":
				c.visible = a["ok"]
		if r["kind"] == "line":
			var t := str((r["text_cb"] as Callable).call())
			var l: Label = r["label"]
			l.text = t
			var tip_cb: Callable = r["tip_cb"]
			l.tooltip_text = str(tip_cb.call()) if t != "" and tip_cb.is_valid() else ""
			(r["row"] as Control).visible = t != ""
			var tcb: Callable = r["token_cb"]
			l.add_theme_color_override("font_color", EditorTheme.color(str(tcb.call()) if tcb.is_valid() else "dim"))
		var n: Label = r["note"]
		if n != null:
			var nc: Variant = r["note_cb"]
			n.text = str((nc as Callable).call()) if nc is Callable else str(nc)
			n.visible = n.text != ""
	reset_size()


## Opens under `anchor` (its left edge; kept on screen), or at the mouse when the anchor is not shown (moved into a "»" menu).
func open_at(anchor: Control) -> void:
	refresh()
	var at := Vector2.ZERO
	if anchor != null and anchor.is_visible_in_tree() and anchor.get_global_rect().position.x > -1000.0:  # (a parked "»" item sits far left)
		at = anchor.get_screen_transform() * Vector2(0, anchor.size.y)
	elif get_parent() != null:
		var vp := (get_parent() as Node).get_viewport()
		at = vp.get_popup_base_transform() * vp.get_mouse_position()
	var w := get_contents_minimum_size().x * content_scale_factor
	var host: Node = anchor if anchor != null else get_parent()
	var win: Window = host.get_window() if host != null else null
	if win != null and DisplayServer.get_name() != "headless":  # keep it inside the editor window (screen coordinates, like `at`)
		var left := float(win.position.x) if not win.gui_embed_subwindows else 0.0
		at.x = clampf(at.x, left, maxf(left, left + win.size.x - w - 4.0))
	position = Vector2i(at)
	popup()


## Row controls by action id (tests drive them by action).
func control_of(action: String) -> Control:
	for r: Dictionary in _rows:
		if r["action"] == action:
			return r["control"]
	return null


## The texts the popover shows now (tests).
func texts() -> Array:
	var out: Array = []
	for r: Dictionary in _rows:
		if r["kind"] == "line":
			if (r["row"] as Control).visible:
				out.append((r["label"] as Label).text)
		elif r["control"] != null and r["kind"] != "choice":
			out.append((r["control"] as Button).text)
	return out
