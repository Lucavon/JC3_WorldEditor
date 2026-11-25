class_name OptionPicker
extends PopupPanel
## R3-d (plan §R3.4, guidelines §4b): the picker of a big list (an enum with more than 15 options, or `widget: "option_picker"`). A
## non-modal popover opened from the field's value button, beside the dock that holds the field (never over the field): search (label,
## detail, raw value, keywords), the options in their groups (with counts), None pinned on top for an optional field, a preview pane
## (name, detail, raw value; `preview_host` for a type's own preview: R3-h's audio player). A single click selects and previews, a
## double click / Enter / Choose applies (`chosen`), Esc / Cancel / a click outside closes without a change (`cancelled`). Up to 720 x
## 500 px, smaller in a small window. Recent choices of the same field come first (this session).
## Options: [{value, label, group?, detail?, keywords?}] (the schema's option format, `options_from` resolved).

signal chosen(value)
signal cancelled
## The selection moved (a click, the arrow keys): R3-h plays the track.
signal previewed(option: Dictionary)

const MAX_SIZE := Vector2(720, 500)
const RECENT_MAX := 5
static var _recent: Dictionary = {}  ## field key -> [values], newest first (this session)

var options: Array = []
var field_key := ""  ## identifies the field for the recent list ("<kind>.<prop>")
var search: LineEdit
var tree: Tree
var title_label: Label
var preview_name: Label
var preview_detail: Label
var preview_value: Label
var preview_host: VBoxContainer  ## R3-h: a type's own preview (the audio player) goes here
var choose_btn: Button
var audio: AudioPreview  ## R3-h: the music player (options with `preview: "music"`)
var current = null
var _selected := -1  ## index into options (-2 = None)
var _done := false
var _optional := false


func setup(p_options: Array, p_current, p_title: String, p_optional: bool, p_field_key: String = "", p_preview: String = "") -> void:
	options = p_options
	current = p_current
	field_key = p_field_key
	_optional = p_optional
	name = "option_picker"
	var root := VBoxContainer.new()
	root.add_theme_constant_override("separation", 6)
	add_child(root)
	title_label = Label.new()
	title_label.text = p_title
	title_label.theme_type_variation = "TitleLabel"
	root.add_child(title_label)
	var body := HBoxContainer.new()
	body.size_flags_vertical = Control.SIZE_EXPAND_FILL
	body.add_theme_constant_override("separation", 10)
	root.add_child(body)
	var left := VBoxContainer.new()
	left.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	left.size_flags_stretch_ratio = 1.6
	body.add_child(left)
	search = LineEdit.new()
	search.name = "search"
	search.placeholder_text = "Search %d options" % options.size()
	search.clear_button_enabled = true
	search.right_icon = EditorIcons.icon("search", EditorIcons.SIZE_SMALL) if EditorIcons.has("search") else null
	search.text_changed.connect(func(_t: String) -> void: refresh())
	search.gui_input.connect(_on_search_key)
	left.add_child(search)
	tree = Tree.new()
	tree.name = "list"
	tree.hide_root = true
	tree.size_flags_vertical = Control.SIZE_EXPAND_FILL
	tree.custom_minimum_size = Vector2(260, 200)
	tree.item_selected.connect(_on_selected)
	tree.item_activated.connect(apply)
	left.add_child(tree)
	var right := VBoxContainer.new()
	right.name = "preview"
	right.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	right.custom_minimum_size.x = 200
	body.add_child(right)
	preview_name = Label.new()
	preview_name.theme_type_variation = "TitleLabel"
	preview_name.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	preview_name.custom_minimum_size.x = 180
	right.add_child(preview_name)
	preview_detail = Label.new()
	preview_detail.theme_type_variation = "DimLabel"
	preview_detail.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	preview_detail.custom_minimum_size.x = 180
	right.add_child(preview_detail)
	preview_value = Label.new()
	preview_value.theme_type_variation = "SmallLabel"
	preview_value.autowrap_mode = TextServer.AUTOWRAP_ARBITRARY
	preview_value.custom_minimum_size.x = 180
	right.add_child(preview_value)
	preview_host = VBoxContainer.new()
	preview_host.name = "preview_host"
	right.add_child(preview_host)
	if p_preview == "music":
		audio = AudioPreview.new()
		preview_host.add_child(audio)
		previewed.connect(func(o: Dictionary) -> void: audio.set_track(str(o.get("value", "none")) if not o.is_empty() else "none"))
	tree.gui_input.connect(func(e: InputEvent) -> void:  # Space plays / pauses only while the list has the focus
		var k := e as InputEventKey
		if audio != null and k != null and k.pressed and k.keycode == KEY_SPACE:
			audio.toggle()
			tree.accept_event())
	var row := HBoxContainer.new()
	row.alignment = BoxContainer.ALIGNMENT_END
	root.add_child(row)
	var cancel := Button.new()
	cancel.name = "cancel"
	cancel.text = "Cancel"
	cancel.pressed.connect(cancel_pick)
	row.add_child(cancel)
	choose_btn = Button.new()
	choose_btn.name = "choose"
	choose_btn.text = "Choose"
	choose_btn.theme_type_variation = "AccentButton"
	choose_btn.pressed.connect(apply)
	row.add_child(choose_btn)
	popup_hide.connect(func() -> void:
		if audio != null:
			audio.stop()  # the preview stops when the picker closes
		if not _done:
			_done = true
			cancelled.emit())
	refresh()


## Rebuilds the list for the search text: None (optional fields), recent choices, then each group with its count.
func refresh() -> void:
	tree.clear()
	var root := tree.create_item()
	var q := search.text.strip_edges().to_lower() if search != null else ""
	var words := Array(q.split(" ", false))
	var hits: Array = []
	for i in options.size():
		var o: Dictionary = options[i]
		if _is_none(o):
			continue
		var hay := _hay(o)
		if words.all(func(w: String) -> bool: return hay.contains(w)):  # every word somewhere (label, detail, raw id, keywords, group)
			hits.append(i)
	var first_sel: TreeItem = null
	if _optional and q == "":
		var none_i := _none_index()
		var it := tree.create_item(root)
		it.set_text(0, "None")
		it.set_tooltip_text(0, str(options[none_i].get("detail", "no value")) if none_i >= 0 else "no value")
		it.set_metadata(0, none_i if none_i >= 0 else -2)
		if current == null or (none_i >= 0 and Schemas.same(options[none_i]["value"], current)):
			first_sel = it
	var recent: Array = (_recent.get(field_key, []) as Array) if q == "" else []
	if not recent.is_empty():
		var rg := _group(root, "Recent", recent.size())
		for v in recent:
			var i := _index_of(v)
			if i >= 0:
				_item(rg, i)
	var groups: Array = []
	var by: Dictionary = {}
	for i: int in hits:
		var g := str(options[i].get("group", ""))
		if not by.has(g):
			by[g] = []
			groups.append(g)
		(by[g] as Array).append(i)
	for g: String in groups:
		var parent: TreeItem = root if (g == "" or groups.size() == 1) else _group(root, g, (by[g] as Array).size())
		for i: int in by[g]:
			var it := _item(parent, i)
			if first_sel == null and current != null and Schemas.same(options[i]["value"], current):
				first_sel = it
	if first_sel == null and q != "":
		first_sel = _first_option(root)
	if first_sel != null:
		first_sel.select(0)
		tree.scroll_to_item(first_sel)
	else:
		_show_preview(-1)


func _group(root: TreeItem, title: String, n: int) -> TreeItem:
	var g := tree.create_item(root)
	g.set_text(0, "%s (%d)" % [title, n])
	g.set_selectable(0, false)
	g.set_custom_color(0, EditorTheme.color("dim"))
	g.set_metadata(0, -1)
	return g


func _item(parent: TreeItem, i: int) -> TreeItem:
	var o: Dictionary = options[i]
	var it := tree.create_item(parent)
	it.set_text(0, str(o.get("label", o["value"])))
	it.set_tooltip_text(0, "%s\n%s" % [str(o.get("detail", "")), str(o["value"])])
	it.set_metadata(0, i)
	return it


func _first_option(root: TreeItem) -> TreeItem:
	var it := root.get_first_child()
	while it != null:
		if int(it.get_metadata(0)) >= 0 or int(it.get_metadata(0)) == -2:
			return it
		var c := it.get_first_child()
		if c != null:
			return c
		it = it.get_next()
	return null


static func _is_none(o: Dictionary) -> bool:
	return str(o["value"]) == "none" or o["value"] == null


func _none_index() -> int:
	for i in options.size():
		if _is_none(options[i]):
			return i
	return -1


func _index_of(v) -> int:
	for i in options.size():
		if Schemas.same(options[i]["value"], v):
			return i
	return -1


static func _hay(o: Dictionary) -> String:
	var kw: Array = o.get("keywords", [])
	return ("%s %s %s %s %s" % [o.get("label", ""), o.get("detail", ""), str(o["value"]), " ".join(PackedStringArray(kw.map(func(k): return str(k)))),
		o.get("group", "")]).to_lower()


func _on_selected() -> void:
	var it := tree.get_selected()
	_selected = int(it.get_metadata(0)) if it != null else -1
	_show_preview(_selected)


func _show_preview(i: int) -> void:
	DialogReason.set_greyed(choose_btn, "Pick a row in the list first" if i == -1 else "")
	if i == -2:
		preview_name.text = "None"
		preview_detail.text = "No value: the field stays empty"
		preview_value.text = ""
		previewed.emit({})
		return
	if i < 0:
		preview_name.text = "Nothing matches" if search.text != "" else ""
		preview_detail.text = ""
		preview_value.text = ""
		return
	var o: Dictionary = options[i]
	preview_name.text = str(o.get("label", o["value"]))
	preview_detail.text = str(o.get("detail", "")) + ("\n%s" % o["group"] if str(o.get("group", "")) != "" else "")
	preview_value.text = "value: %s" % str(o["value"])
	previewed.emit(o)


## The selected option, as the value the field gets (None: null).
func selected_value():
	if _selected == -2:
		return null
	return options[_selected]["value"] if _selected >= 0 else current


func apply() -> void:
	if _selected == -1 or _done:
		return
	_done = true
	var v = selected_value()
	if v != null and field_key != "":
		var r: Array = (_recent.get(field_key, []) as Array).filter(func(x) -> bool: return not Schemas.same(x, v))
		r.push_front(v)
		_recent[field_key] = r.slice(0, RECENT_MAX)
	chosen.emit(v)
	hide()


func cancel_pick() -> void:
	if not _done:
		_done = true
		cancelled.emit()
	hide()


## Arrow keys move the list while the search box has the focus; Enter applies; Esc cancels.
func _on_search_key(e: InputEvent) -> void:
	var k := e as InputEventKey
	if k == null or not k.pressed:
		return
	if k.keycode in [KEY_DOWN, KEY_UP]:
		tree.grab_focus()
		var it := tree.get_selected()
		if it == null:
			it = _first_option(tree.get_root())
			if it != null:
				it.select(0)
		search.accept_event()
	elif k.keycode in [KEY_ENTER, KEY_KP_ENTER]:
		apply()
		search.accept_event()


func _unhandled_key_input(e: InputEvent) -> void:
	var k := e as InputEventKey
	if k != null and k.pressed and k.keycode in [KEY_ENTER, KEY_KP_ENTER] and visible:
		apply()


## Opens beside `field`: on the side away from the dock that holds it (left of a right-dock field, right of a left-dock field), never
## over the field; at most MAX_SIZE, inside the window (screen coordinates for an OS-window popup).
func open_beside(field: Control) -> void:
	var win := field.get_window()
	var k := maxf(win.content_scale_factor, 0.01) if win != null else 1.0  # Interface scale: canvas units -> window pixels
	var ws := Vector2(win.size) / k if win != null else Vector2(1280, 720)
	var sz := Vector2(minf(MAX_SIZE.x, ws.x * 0.6), minf(MAX_SIZE.y, ws.y - 40.0))
	var r := field.get_global_rect()
	var col: Control = field  # the dock column that holds the field: the outermost ancestor still narrower than half the window
	while col.get_parent() is Control and (col.get_parent() as Control).get_global_rect().size.x < ws.x * 0.45:
		col = col.get_parent() as Control
	var cr := col.get_global_rect()
	r = Rect2(cr.position.x, r.position.y, cr.size.x, r.size.y)
	var right_side := r.get_center().x < ws.x * 0.5
	var x := r.end.x + 8.0 if right_side else r.position.x - sz.x - 8.0
	x = clampf(x, 4.0, maxf(4.0, ws.x - sz.x - 4.0))
	var y := clampf(r.position.y - 40.0, 4.0, maxf(4.0, ws.y - sz.y - 4.0))
	var at := Vector2(x, y) * k
	if win != null and not win.gui_embed_subwindows:
		at += Vector2(win.position)
	popup(Rect2i(Vector2i(at), Vector2i(sz * k)))
	search.grab_focus()
