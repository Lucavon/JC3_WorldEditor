class_name CommandSearch
extends PopupPanel
## UI-9 (docs/work-plans/ui-redesign.md §9; Blender's F3, VS Code's command palette): one box over every action of ctx.actions. A row shows
## the action's label, its menu path ("Tools › Terrain", so "terrain flatten" finds Flatten) and its key by the user's layout; an action
## that cannot run now is greyed with its reason instead of the path. Matching: every word of the query in the label, the keywords, the
## menu path or the id; the label ranks first. Recently run actions come first (kept per user). Enter / click runs the action, Up / Down
## move, Esc closes. Opened by help.search (F3, Ctrl+Shift+P) and the search box at the right end of the menu bar.

const WIDTH := 600.0
const MAX_RESULTS := 60
const RECENT_MAX := 8
const RECENT_FILE := "user://command_search.cfg"
## Names of the popups that are not menu-bar menus (header popovers, context menus), for the path column.
const SURFACES := {"@layers": "Layers ▾", "@snap_step": "Snap step ▾", "@play_menu": "Play ▾", "@game_pill": "Game pill",
	"@map_context": "Map right-click", "@outliner_context": "Outliner right-click"}

var actions: Actions
var menus: ShellMenus
var field: LineEdit
var list: VBoxContainer
var scroll: ScrollContainer
var results: Array = []  ## [{id, label, path, key, ok, reason}] as shown
var selected := 0
var recent: Array = []  ## action ids, newest first
var recent_path := ""  ## "" = not kept (headless runs unless a test points it somewhere)


func setup(p_actions: Actions, p_menus: ShellMenus) -> void:
	actions = p_actions
	menus = p_menus
	name = "command_search"
	recent_path = str(Engine.get_meta("jc3_search_path", "" if DisplayServer.get_name() == "headless" else RECENT_FILE))
	_load_recent()
	var box := VBoxContainer.new()
	box.custom_minimum_size.x = WIDTH
	add_child(box)
	field = LineEdit.new()
	field.placeholder_text = "Search actions, panels, modes and tools"
	field.right_icon = EditorIcons.icon("search", EditorIcons.SIZE_SMALL)
	field.clear_button_enabled = true
	field.text_changed.connect(func(_t: String) -> void: refresh())
	field.text_submitted.connect(func(_t: String) -> void: run_selected())
	field.gui_input.connect(_on_field_input)
	box.add_child(field)
	scroll = ScrollContainer.new()
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	scroll.custom_minimum_size.y = 14 * (EditorTheme.ROW + 2)
	box.add_child(scroll)
	list = VBoxContainer.new()
	list.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	list.add_theme_constant_override("separation", 0)
	scroll.add_child(list)


## Opens at the top centre of the editor window with an empty query (recent actions first).
func open() -> void:
	field.text = ""
	refresh()
	var win := get_parent().get_window() if get_parent() != null else null
	var at := Vector2i.ZERO
	if win != null:
		at = Vector2i(Vector2(win.size.x - WIDTH * win.content_scale_factor, 80.0 * win.content_scale_factor) * 0.5) + (win.position if not win.gui_embed_subwindows else Vector2i.ZERO)
	position = at
	popup()
	reset_size()
	field.grab_focus()


# --- the index ---------------------------------------------------------------------------------------

## Every runnable action as {id, label, path, key, ok, reason, keywords}.
func entries() -> Array:
	var out: Array = []
	for id: String in actions.ids():
		if not actions.has_handler(id) or id == "help.search":
			continue
		var a := actions.available(id)
		out.append({"id": id, "label": actions.label(id), "path": path_of(id), "key": actions.key(id), "ok": bool(a["ok"]),
			"reason": str(a["reason"]), "keywords": actions.keywords(id)})
	return out


## "Tools › Terrain" for an item in the menu bar; a header popover or context menu by its name when no menu has it; "" for none.
func path_of(id: String) -> String:
	var paths := menus.paths_of(id)
	for p: String in paths:
		if not p.begins_with("@"):
			return p.replace("/", " › ")
	for p: String in paths:
		var root := p.get_slice("/", 0)
		if SURFACES.has(root):
			return str(SURFACES[root])
	return ""


## The ranked matches of a query (all words must match somewhere); empty = recent first, then everything by label.
func search(query: String) -> Array:
	var q := query.strip_edges().to_lower()
	var words := Array(q.split(" ", false))
	var scored: Array = []
	for e: Dictionary in entries():
		var lab := str(e["label"]).to_lower()
		var kw := " ".join(PackedStringArray((e["keywords"] as Array).map(func(k: Variant) -> String: return str(k)))).to_lower()
		var hay := "%s %s %s %s" % [lab, kw, str(e["path"]).to_lower(), str(e["id"]).to_lower().replace(".", " ").replace("_", " ")]
		var ok := true
		for w: String in words:
			if not hay.contains(w):
				ok = false
				break
		if not ok:
			continue
		var s := 0.0
		if q == "":
			s = 0.0
		elif lab == q:
			s = 100.0
		elif lab.begins_with(q):
			s = 80.0
		elif words.all(func(w: String) -> bool: return (" " + lab).contains(" " + w)):
			s = 60.0
		elif words.all(func(w: String) -> bool: return lab.contains(w)):
			s = 50.0
		elif kw.contains(q):
			s = 40.0
		else:
			s = 20.0
		var r := recent.find(e["id"])
		if r >= 0:
			s += 30.0 * float(RECENT_MAX - r) / RECENT_MAX if q != "" else 1000.0 - r
		if e["ok"]:
			s += 5.0
		e["score"] = s
		scored.append(e)
	scored.sort_custom(func(a: Dictionary, b: Dictionary) -> bool:
		if a["score"] != b["score"]:
			return a["score"] > b["score"]
		if str(a["label"]).length() != str(b["label"]).length():  # the closer match: the query is more of a shorter label
			return str(a["label"]).length() < str(b["label"]).length()
		return str(a["label"]).naturalnocasecmp_to(str(b["label"])) < 0)
	return scored.slice(0, MAX_RESULTS)


# --- the list ----------------------------------------------------------------------------------------

func refresh() -> void:
	results = search(field.text)
	selected = 0
	for c in list.get_children():
		list.remove_child(c)
		c.queue_free()
	for i in results.size():
		list.add_child(_row(results[i], i))
	if results.is_empty():
		var none := Label.new()
		none.theme_type_variation = "DimLabel"
		none.text = "No action matches \"%s\"" % field.text
		list.add_child(none)
	_show_selected()


func _row(e: Dictionary, i: int) -> Button:
	var b := Button.new()
	b.theme_type_variation = "FlatButton"
	b.toggle_mode = true
	b.focus_mode = Control.FOCUS_NONE
	b.custom_minimum_size = Vector2(WIDTH - 16, EditorTheme.ROW + 2)
	b.tooltip_text = actions.tooltip(e["id"])
	b.set_meta("action", e["id"])
	b.pressed.connect(func() -> void:
		selected = i
		run_selected())
	var row := HBoxContainer.new()
	row.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	row.offset_left = 8
	row.offset_right = -8
	row.mouse_filter = Control.MOUSE_FILTER_IGNORE
	b.add_child(row)
	var name_ := Label.new()
	name_.text = str(e["label"])
	name_.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	name_.clip_text = true
	name_.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	name_.mouse_filter = Control.MOUSE_FILTER_IGNORE
	if not e["ok"]:
		name_.add_theme_color_override("font_color", EditorTheme.color("dim"))
	row.add_child(name_)
	var where := Label.new()
	where.theme_type_variation = "DimLabel"
	where.text = str(e["path"]) if e["ok"] else str(e["reason"])
	where.clip_text = true
	where.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	where.custom_minimum_size.x = 220
	where.horizontal_alignment = HORIZONTAL_ALIGNMENT_RIGHT
	where.mouse_filter = Control.MOUSE_FILTER_IGNORE
	if not e["ok"]:
		where.add_theme_color_override("font_color", EditorTheme.color("warn"))
	row.add_child(where)
	var k := Label.new()
	k.theme_type_variation = "DimLabel"
	k.text = str(e["key"])
	k.custom_minimum_size.x = 90
	k.horizontal_alignment = HORIZONTAL_ALIGNMENT_RIGHT
	k.mouse_filter = Control.MOUSE_FILTER_IGNORE
	row.add_child(k)
	return b


func _show_selected() -> void:
	var i := 0
	for c in list.get_children():
		if c is Button:
			(c as Button).set_pressed_no_signal(i == selected)
			if i == selected and is_inside_tree():
				scroll.ensure_control_visible.call_deferred(c)
			i += 1


func _on_field_input(e: InputEvent) -> void:
	if not (e is InputEventKey) or not e.pressed:
		return
	match (e as InputEventKey).keycode:
		KEY_DOWN:
			selected = mini(selected + 1, results.size() - 1)
			_show_selected()
			field.accept_event()
		KEY_UP:
			selected = maxi(selected - 1, 0)
			_show_selected()
			field.accept_event()
		KEY_ESCAPE:
			hide()
			field.accept_event()


## Runs the highlighted result (when it can run now) and remembers it as recent.
func run_selected() -> bool:
	if selected < 0 or selected >= results.size():
		return false
	var e: Dictionary = results[selected]
	if not e["ok"]:
		return false
	hide()
	remember(e["id"])
	return actions.run(e["id"])


func remember(id: String) -> void:
	recent.erase(id)
	recent.push_front(id)
	recent = recent.slice(0, RECENT_MAX)
	if recent_path != "":
		var cf := ConfigFile.new()
		cf.set_value("search", "recent", recent)
		cf.save(recent_path)


func _load_recent() -> void:
	if recent_path == "":
		return
	var cf := ConfigFile.new()
	if cf.load(recent_path) == OK:
		recent = Array(cf.get_value("search", "recent", []))
