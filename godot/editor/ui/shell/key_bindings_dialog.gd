class_name KeyBindingsDialog
extends AcceptDialog
## Edit > Keyboard shortcuts... (also a button in Preferences): every key row of the shortcut table with its keys as the user's layout
## shows them. Pick a row, press Change and then the new key (Esc cancels); Remove clears it, Reset gives it its default keys back. The
## keys are kept per user (user://shortcuts.cfg, Shortcuts.set_keys); a key another action of the same context already uses is shown as
## a warning, not refused (the user decides). Menus and tooltips show the new key at once.

signal keys_changed

var shortcuts: Shortcuts
var tree: Tree
var filter: LineEdit
var note: Label
var change_btn: Button
var _capturing := ""  ## the action waiting for its new key ("" = none)


func setup(p_shortcuts: Shortcuts) -> void:
	shortcuts = p_shortcuts
	title = "Keyboard shortcuts"
	ok_button_text = "Close"
	min_size = Vector2i(640, 520)
	var v := VBoxContainer.new()
	add_child(v)
	filter = LineEdit.new()
	filter.placeholder_text = "Find an action or a key"
	filter.clear_button_enabled = true
	filter.text_changed.connect(func(_t: String) -> void: fill())
	v.add_child(filter)
	tree = Tree.new()
	tree.columns = 3
	tree.hide_root = true
	tree.column_titles_visible = true
	tree.set_column_title(0, "Action")
	tree.set_column_title(1, "Key")
	tree.set_column_title(2, "Where")
	tree.set_column_expand_ratio(0, 3)
	tree.size_flags_vertical = Control.SIZE_EXPAND_FILL
	tree.custom_minimum_size.y = 360
	tree.item_activated.connect(func() -> void: start_capture())
	v.add_child(tree)
	var row := HBoxContainer.new()
	v.add_child(row)
	change_btn = Button.new()
	change_btn.text = "Change..."
	change_btn.tooltip_text = "Then press the new key (Esc cancels)"
	change_btn.pressed.connect(start_capture)
	row.add_child(change_btn)
	for b: Array in [["Remove", "This action gets no key", func() -> void: _apply([])],
			["Reset", "The action's default keys", func() -> void:
				var id := selected()
				if id != "":
					_apply(shortcuts.default_keys(id))]]:
		var bt := Button.new()
		bt.text = b[0]
		bt.tooltip_text = b[1]
		bt.pressed.connect(b[2])
		row.add_child(bt)
	note = Label.new()
	note.theme_type_variation = "DimLabel"
	note.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	note.custom_minimum_size.x = 400
	note.text = "Keys are shown as your keyboard prints them. Double-click a row (or Change...) and press the new key."
	v.add_child(note)
	fill()


func fill() -> void:
	var keep := selected()
	tree.clear()
	var root := tree.create_item()
	var q := filter.text.strip_edges().to_lower()
	for r: Dictionary in shortcuts.rows():
		if r["context"] == Shortcuts.MOUSE:
			continue
		var keys := shortcuts.key_text(r["id"])
		if q != "" and not (str(r["label"]).to_lower().contains(q) or keys.to_lower().contains(q)):
			continue
		var it := tree.create_item(root)
		it.set_text(0, str(r["label"]))
		it.set_tooltip_text(0, str(r["id"]))
		it.set_text(1, keys if keys != "" else "-")
		it.set_text(2, str(Shortcuts.CONTEXT_TITLES.get(r["context"], r["context"])))
		it.set_metadata(0, r["id"])
		if shortcuts.is_rebound(r["id"]):
			it.set_custom_color(1, EditorTheme.color("accent"))
		if r["id"] == keep:
			it.select(0)


## The id of the selected row ("" = none).
func selected() -> String:
	var it := tree.get_selected() if tree != null else null
	return str(it.get_metadata(0)) if it != null else ""


func start_capture() -> void:
	_capturing = selected()
	if _capturing != "":
		note.text = "Press the new key for \"%s\" (Esc cancels)." % shortcuts.rows().filter(func(r: Dictionary) -> bool: return r["id"] == _capturing)[0]["label"]


func is_capturing() -> bool:
	return _capturing != ""


## The key event while capturing (also the tests' way in).
func capture(e: InputEventKey) -> void:
	if _capturing == "" or not e.pressed or e.echo:
		return
	if e.keycode in [KEY_SHIFT, KEY_CTRL, KEY_ALT, KEY_META]:
		return  # wait for the key itself
	var id := _capturing
	_capturing = ""
	if e.keycode == KEY_ESCAPE:
		note.text = "Not changed."
		return
	tree_select(id)
	_apply([Shortcuts.event_text(e)])


func tree_select(id: String) -> void:
	for it: TreeItem in tree.get_root().get_children():
		if str(it.get_metadata(0)) == id:
			it.select(0)


func _apply(keys: Array) -> void:
	var id := selected()
	if id == "":
		return
	shortcuts.set_keys(id, keys)
	var clash := shortcuts.conflicts().filter(func(c: Array) -> bool: return c[0] == id or c[1] == id)
	note.text = ("Now %s." % (shortcuts.key_text(id) if not keys.is_empty() else "no key")) + \
		(" Warning: %s also uses it." % ", ".join(clash.map(func(c: Array) -> String: return c[1] if c[0] == id else c[0])) if not clash.is_empty() else "")
	fill()
	keys_changed.emit()


func _input(event: InputEvent) -> void:
	if _capturing != "" and event is InputEventKey:
		capture(event)
		get_viewport().set_input_as_handled()
