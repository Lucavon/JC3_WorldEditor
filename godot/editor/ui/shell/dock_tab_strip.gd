class_name DockTabStrip
extends Container
## UI-1b: the tab strip of a dock slot (docs/work-plans/ui-redesign.md §7). It never scrolls: text tabs while they fit, icon-only tabs
## (tooltip = title) below that width, and one "▾ <current>" list button below that. The slot's TabContainer keeps its own tabs hidden
## and only holds the pages; this strip shows and switches them.

signal tab_selected(index: int)

var _tabs: Array = []  # [{title, icon, badge (R3-b: a problem severity, "" = none)}]
var _current := 0
var _buttons: Array = []  # Button per tab
var _list: MenuButton
var mode := "text"  ## "text" | "icons" | "list" (what fits now; tests)
var _sorting := false


func _init() -> void:
	clip_contents = true
	custom_minimum_size.y = 28
	_list = MenuButton.new()
	_list.flat = true
	_list.visible = false
	_list.get_popup().id_pressed.connect(func(i: int) -> void: select(i, true))
	add_child(_list, false, Node.INTERNAL_MODE_BACK)


func set_tabs(tabs: Array, current: int) -> void:
	_tabs = tabs
	for b in _buttons:
		remove_child(b)
		b.queue_free()
	_buttons = []
	var group := ButtonGroup.new()
	for i in _tabs.size():
		var b := Button.new()
		b.toggle_mode = true
		b.button_group = group
		b.theme_type_variation = "FlatButton"
		b.text = str(_tabs[i]["title"])
		b.tooltip_text = str(_tabs[i]["title"])
		b.focus_mode = Control.FOCUS_NONE
		b.set_meta("title", b.text)
		b.icon = _badge(i)
		b.pressed.connect(select.bind(i, true))
		add_child(b)
		_buttons.append(b)
	select(current, false)
	queue_sort()


func select(i: int, emit: bool = false) -> void:
	if i < 0 or i >= _tabs.size():
		return
	_current = i
	for j in _buttons.size():
		(_buttons[j] as Button).set_pressed_no_signal(j == i)
	_list.text = "▾ " + str(_tabs[i]["title"])
	_list.icon = EditorIcons.icon(str(_tabs[i]["icon"]), EditorIcons.SIZE_SMALL) if EditorIcons.has(str(_tabs[i]["icon"])) else null
	if emit:
		tab_selected.emit(i)


## R3-b: a tab's problem badge (the worst severity's icon before its title; null = none).
func _badge(i: int) -> Texture2D:
	var sev := str(_tabs[i].get("badge", ""))
	return ProblemMarks.icon(sev) if sev != "" else null


func current() -> int:
	return _current


func _get_minimum_size() -> Vector2:
	return Vector2(40, custom_minimum_size.y)


func _notification(what: int) -> void:
	if what == NOTIFICATION_SORT_CHILDREN:
		_sort()


func _sort() -> void:
	if _sorting:
		return
	_sorting = true
	# measured, not tried: changing a button's text inside the sort would queue another sort
	var want := func(icons: bool) -> float:
		var w := 0.0
		for b: Button in _buttons:
			var sb := b.get_theme_stylebox("normal")
			var pad := sb.get_margin(SIDE_LEFT) + sb.get_margin(SIDE_RIGHT) if sb != null else 12.0
			if icons:
				w += EditorIcons.SIZE_SMALL + pad
			else:
				w += b.get_theme_font("font").get_string_size(str(b.get_meta("title")), HORIZONTAL_ALIGNMENT_LEFT, -1,
					b.get_theme_font_size("font_size")).x + pad
		return w
	var m := "text"
	if want.call(false) > size.x:
		m = "icons" if want.call(true) <= size.x else "list"
	if m != mode or _buttons.any(func(b: Button) -> bool: return (b.text == "") != (m == "icons")):
		mode = m
		for i in _buttons.size():
			var b: Button = _buttons[i]
			b.text = "" if mode == "icons" else str(b.get_meta("title"))
			b.icon = (EditorIcons.icon(str(_tabs[i]["icon"]), EditorIcons.SIZE_SMALL) if EditorIcons.has(str(_tabs[i]["icon"])) else null) if mode == "icons" else _badge(i)
	var x := 0.0
	for b: Button in _buttons:
		b.visible = mode != "list"
		if b.visible:
			var w := b.get_combined_minimum_size().x
			fit_child_in_rect(b, Rect2(x, 0, w, size.y))
			x += w
	_list.visible = mode == "list"
	if _list.visible:
		var pm := _list.get_popup()
		pm.clear()
		for i in _tabs.size():
			pm.add_radio_check_item(str(_tabs[i]["title"]), i)
			pm.set_item_checked(i, i == _current)
		fit_child_in_rect(_list, Rect2(0, 0, size.x, size.y))
	_sorting = false
