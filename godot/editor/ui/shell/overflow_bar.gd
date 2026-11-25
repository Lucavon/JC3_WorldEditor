class_name OverflowBar
extends Container
## UI-1a: a one-row bar that never clips (docs/work-plans/ui-redesign.md §8). Children are laid out left to right; when they do not fit,
## the bar first drops the labels of low-priority buttons (icon only), then moves whole items from the lowest priority into a "»" menu at
## its right end, until the rest fits. Priorities decide, not window-size breakpoints.
## Child metadata (set with `add_item`, or set_meta on your own children):
##   priority: int     1 = stays longest (default 5)
##   label_priority    when its label goes (default = priority); only buttons with an icon lose their label
##   action: String    the Actions id the »-menu entry runs (with its check mark and disabled reason); without one the item is not listed
##   spacer: true      takes the free width (several share it); never moves to the menu
## Items a feature hides itself (visible = false) are skipped; items the bar moved out are parked outside its rect (not hidden, so the
## feature's own visibility is never touched).

const MORE_META := "overflow_more"

var actions: Actions  ## for the »-menu entries (labels, check marks, reasons)
var separation := 4
var more: MenuButton  ## the "»" button (shown only when something moved into it)
var _compact: Dictionary = {}  # child -> true while its label is dropped
var _moved: Array = []  # children parked in the menu, left to right
var _sorting := false


func _init() -> void:
	clip_contents = true
	more = MenuButton.new()
	more.text = "»"
	more.tooltip_text = "More"
	more.flat = true
	more.set_meta(MORE_META, true)
	more.visible = false
	more.about_to_popup.connect(_fill_more)
	more.get_popup().id_pressed.connect(_on_more_pressed)
	add_child(more, false, Node.INTERNAL_MODE_BACK)


## Adds a child with its overflow metadata. Returns it.
func add_item(c: Control, priority: int = 5, action: String = "", label_priority: int = -1) -> Control:
	c.set_meta("priority", priority)
	if action != "":
		c.set_meta("action", action)
	if label_priority >= 0:
		c.set_meta("label_priority", label_priority)
	add_child(c)
	return c


## An expanding gap.
func add_spacer() -> Control:
	var s := Control.new()
	s.set_meta("spacer", true)
	s.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(s)
	return s


## Children the bar currently shows in the »-menu (tests, docs).
func moved_items() -> Array:
	return _moved.duplicate()


func is_compact(c: Control) -> bool:
	return _compact.has(c)


## The action ids of the items the bar shows now (not moved into »; tests).
func action_items_shown() -> Array:
	var out: Array = []
	for c: Control in _items():
		if not _moved.has(c) and c.has_meta("action"):
			out.append(str(c.get_meta("action")))
	return out


func _items() -> Array:
	var out: Array = []
	for c in get_children():
		if c is Control and (c as Control).visible and not (c as Control).has_meta(MORE_META):
			out.append(c)
	return out


func _get_minimum_size() -> Vector2:
	var h := 0.0
	for c: Control in _items():
		h = maxf(h, c.get_combined_minimum_size().y)
	h = maxf(h, more.get_combined_minimum_size().y)
	return Vector2(more.get_combined_minimum_size().x, h)  # the bar may shrink to its "»" alone


func _notification(what: int) -> void:
	if what == NOTIFICATION_SORT_CHILDREN:
		_sort()


func _width_of(c: Control) -> float:
	return 0.0 if c.has_meta("spacer") else c.get_combined_minimum_size().x


func _set_compact(c: Control, on: bool) -> void:
	if not (c is Button) or (c as Button).icon == null:
		return
	var b := c as Button
	if on and not _compact.has(c):
		_compact[c] = b.text
		b.text = ""
	elif not on and _compact.has(c):
		b.text = str(_compact[c])
		_compact.erase(c)


func _prio(c: Control, key: String) -> int:
	if key == "label_priority" and not c.has_meta("label_priority"):
		return int(c.get_meta("priority", 5))
	return int(c.get_meta(key, 5))


func _sort() -> void:
	if _sorting:
		return
	_sorting = true
	var items := _items()
	var avail := size.x
	for c: Control in items:
		_set_compact(c, false)
	var total := func(list: Array) -> float:
		var w := 0.0
		var n := 0
		for c: Control in list:
			w += _width_of(c)
			n += 1
		return w + separation * maxf(0.0, n - 1)
	var shown: Array = items.duplicate()
	# 1. one list of steps, lowest priority first: at each priority level the labels go before the items do (a label of priority 3 goes
	# before an item of priority 3, after every item of priority 4); inside a level the rightmost first
	var out: Array = []
	if total.call(shown) > avail:
		var more_w := more.get_combined_minimum_size().x + separation
		var steps: Array = []  # [level, 0 = label / 1 = item, index, control]
		for c: Control in shown:
			if c.has_meta("spacer"):
				continue
			if c is Button and (c as Button).icon != null and (c as Button).text != "":
				steps.append([_prio(c, "label_priority"), 0, c.get_index(), c])
			steps.append([_prio(c, "priority"), 1, c.get_index(), c])
		steps.sort_custom(func(a: Array, b: Array) -> bool:
			if a[0] != b[0]:
				return a[0] > b[0]
			if a[1] != b[1]:
				return a[1] < b[1]
			return a[2] > b[2])
		for st: Array in steps:
			var reserve: float = more_w if not out.is_empty() or st[1] == 1 else 0.0
			if total.call(shown) + reserve <= avail:
				break
			var c: Control = st[3]
			if st[1] == 0:
				if shown.has(c):
					_set_compact(c, true)
			elif shown.has(c):
				shown.erase(c)
				out.append(c)
	out.sort_custom(func(a: Control, b: Control) -> bool: return a.get_index() < b.get_index())
	_moved = out
	more.visible = not out.is_empty()
	# 3. place: spacers share what is left
	var spacers := shown.filter(func(c: Control) -> bool: return c.has_meta("spacer"))
	var free := maxf(0.0, avail - total.call(shown) - ((more.get_combined_minimum_size().x + separation) if more.visible else 0.0))
	var x := 0.0
	for c: Control in shown:
		var w: float = _width_of(c)
		if c.has_meta("spacer"):
			w = free / spacers.size()
		var h := minf(c.get_combined_minimum_size().y, size.y) if c.size_flags_vertical & Control.SIZE_SHRINK_CENTER else size.y
		fit_child_in_rect(c, Rect2(x, (size.y - h) * 0.5, w, h))
		x += w + separation
	for c: Control in out:
		fit_child_in_rect(c, Rect2(-100000, 0, _width_of(c), size.y))  # parked: outside the clipped rect, no input
	if more.visible:
		var mw := more.get_combined_minimum_size().x
		fit_child_in_rect(more, Rect2(avail - mw, 0, mw, size.y))
	_sorting = false


func _fill_more() -> void:
	var pm := more.get_popup()
	pm.clear()
	var i := 0
	for c: Control in _moved:
		var act := str(c.get_meta("action", ""))
		var text := _item_text(c)
		if act != "" and actions != null and actions.has(act):
			text = actions.label(act)
		if text == "":
			continue
		if act != "" and actions != null and actions.is_toggle(act):
			pm.add_check_item(text, i)
			pm.set_item_checked(pm.get_item_index(i), actions.checked(act))
		else:
			pm.add_item(text, i)
		var idx := pm.get_item_index(i)
		if act != "" and actions != null:
			var a := actions.available(act)
			pm.set_item_disabled(idx, not a["ok"])
			pm.set_item_tooltip(idx, actions.tooltip(act))
		elif act == "" and not (c is BaseButton):
			pm.set_item_disabled(idx, true)
		pm.set_item_metadata(idx, c)
		i += 1


func _item_text(c: Control) -> String:
	if _compact.has(c):
		return str(_compact[c])
	if c is Button:
		return (c as Button).text if (c as Button).text != "" else (c as Button).tooltip_text.get_slice("\n", 0)
	if c is Label:
		return (c as Label).text
	return str(c.get_meta("menu_text", ""))


func _on_more_pressed(id: int) -> void:
	var pm := more.get_popup()
	var idx := pm.get_item_index(id)
	if idx < 0:
		return
	var c: Control = pm.get_item_metadata(idx)
	var act := str(c.get_meta("action", ""))
	if act != "" and actions != null and actions.has(act):
		actions.run(act)
	elif c is MenuButton:
		(c as MenuButton).show_popup()
	elif c is BaseButton:
		(c as BaseButton).pressed.emit()
		if (c as BaseButton).toggle_mode:
			(c as BaseButton).button_pressed = not (c as BaseButton).button_pressed
