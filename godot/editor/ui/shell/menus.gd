class_name ShellMenus
extends HBoxContainer
## A2 / UI-1a: the menu bar (File, Edit, Select, View, Add, Tools, Game, Build, Window, Help). Features register their items through
## add_item() instead of building a MenuButton of their own: `menus.add_item("File/Recent", "x", cb)` addresses a menu by path, a nested
## name is a submenu that is created on first use. An item may name an action (ctx.actions): its key is shown right-aligned (display only;
## the key itself is dispatched in one place, Shell, so a text field keeps Ctrl+Z / Ctrl+C for itself), and each time the menu opens the
## item reads the action: greyed with the reason as tooltip when it is not available, a check mark for toggles.

## The menu order of plan §4.2 (menus are created in this order the first time anything adds to them; others go after).
const ORDER := ["File", "Edit", "Select", "View", "Add", "Tools", "Game", "Build", "Window", "Help"]

var shortcuts: Shortcuts
var actions: Actions
var _buttons: Dictionary = {}  # top-level menu name -> MenuButton
var _popups: Dictionary = {}  # path -> PopupMenu
var _item_actions: Dictionary = {}  # PopupMenu -> {item id -> action id}
var _next_id := 1


func setup(p_shortcuts: Shortcuts, p_actions: Actions = null) -> void:
	shortcuts = p_shortcuts
	actions = p_actions


## A top-level menu (idempotent). Menus of ORDER keep that order whatever adds first; others are appended.
func add_menu(menu: String, tooltip: String = "") -> MenuButton:
	if _buttons.has(menu):
		return _buttons[menu]
	var b := MenuButton.new()
	b.text = menu
	b.tooltip_text = tooltip
	b.flat = false
	b.switch_on_hover = true
	add_child(b)
	var rank := ORDER.find(menu)
	if rank >= 0:
		var at := 0
		for c in get_children():
			if c != b and ORDER.find((c as MenuButton).text) >= 0 and ORDER.find((c as MenuButton).text) < rank:
				at = c.get_index() + 1
		move_child(b, at)
	_buttons[menu] = b
	var pop := b.get_popup()
	_wire(pop)
	_popups[menu] = pop
	return b


## Adopts a popup that lives elsewhere (the viewport header's Layers ▾) under a path, so features add to it like to any menu.
func register_popup(path: String, pop: PopupMenu) -> void:
	_wire(pop)
	_popups[path] = pop


func button(menu: String) -> MenuButton:
	return _buttons.get(menu)


func has_menu(path: String) -> bool:
	return _popups.has(path)


func _wire(pop: PopupMenu) -> void:
	pop.id_pressed.connect(_on_pressed.bind(pop))
	pop.about_to_popup.connect(_refresh_popup.bind(pop))


## The PopupMenu at a path ("Edit", "View/Map layers"); created on demand.
func popup(path: String) -> PopupMenu:
	if _popups.has(path):
		return _popups[path]
	var cut := path.rfind("/")
	if cut < 0:
		return add_menu(path).get_popup()
	var parent := popup(path.substr(0, cut))
	var sub := PopupMenu.new()
	sub.name = path.substr(cut + 1).validate_node_name()
	_wire(sub)
	parent.add_child(sub)
	parent.add_submenu_node_item(path.substr(cut + 1), sub)
	_popups[path] = sub
	return sub


## Adds an item that calls `cb` (no arguments). `action` = an action id: its key is shown, and its availability / check mark are read
## when the menu opens. Returns the item id.
func add_item(path: String, text: String, cb: Callable, action: String = "") -> int:
	var pop := popup(path)
	var id := _next_id
	_next_id += 1
	if action != "" and actions != null and actions.is_toggle(action):
		pop.add_check_item(text, id)
	else:
		pop.add_item(text, id)
	_finish(pop, id, cb, action)
	return id


## A checkable item; `cb` receives the new state.
func add_check_item(path: String, text: String, cb: Callable, checked: bool = false, action: String = "") -> int:
	var pop := popup(path)
	var id := _next_id
	_next_id += 1
	pop.add_check_item(text, id)
	pop.set_item_checked(pop.get_item_index(id), checked)
	_finish(pop, id, cb, action)
	return id


## A radio item (one of a group, e.g. View > Detail map); `cb` is called with no arguments, the caller sets the check marks
## (set_checked) or `checked_cb` answers them when the menu opens.
func add_radio_item(path: String, text: String, cb: Callable, checked_cb: Callable) -> int:
	var pop := popup(path)
	var id := _next_id
	_next_id += 1
	pop.add_radio_check_item(text, id)
	_finish(pop, id, cb, "")
	pop.set_item_metadata(pop.get_item_index(id), {"cb": cb, "checked": checked_cb})
	pop.set_item_checked(pop.get_item_index(id), checked_cb.is_valid() and bool(checked_cb.call()))
	return id


func add_separator(path: String, label: String = "") -> void:
	popup(path).add_separator(label)


## Removes every item of a menu (a list rebuilt from data, e.g. View > Detail map).
func clear(path: String) -> void:
	var pop := popup(path)
	pop.clear()
	_item_actions.erase(pop)


## Hooks an existing PopupMenu in as a submenu (BuildPlay's Recent list fills its own popup when it opens).
func add_submenu(path: String, text: String, sub: PopupMenu) -> void:
	var pop := popup(path)
	pop.add_child(sub)
	pop.add_submenu_node_item(text, sub)


func set_disabled(path: String, id: int, disabled: bool) -> void:
	var pop := popup(path)
	var i := pop.get_item_index(id)
	if i >= 0:
		pop.set_item_disabled(i, disabled)


func set_text(path: String, id: int, text: String) -> void:
	var pop := popup(path)
	var i := pop.get_item_index(id)
	if i >= 0:
		pop.set_item_text(i, text)


func set_checked(path: String, id: int, on: bool) -> void:
	var pop := popup(path)
	var i := pop.get_item_index(id)
	if i >= 0:
		pop.set_item_checked(i, on)


## Texts of the items of a menu, separators left out (tests, docs).
func item_texts(path: String) -> Array:
	var out: Array = []
	var pop := popup(path)
	for i in pop.item_count:
		if not pop.is_item_separator(i):
			out.append(pop.get_item_text(i))
	return out


## Names of the top-level menus, in bar order.
func menu_names() -> Array:
	var out: Array = []
	for c in get_children():
		out.append((c as MenuButton).text)
	return out


## Runs the item with this text as if it was clicked (tests, scripted use). False when there is none or it is disabled.
func trigger(path: String, text: String) -> bool:
	var pop := popup(path)
	_refresh_popup(pop)
	for i in pop.item_count:
		if pop.get_item_text(i) == text and not pop.is_item_disabled(i):
			_on_pressed(pop.get_item_id(i), pop)
			return true
	return false


## UI-9: the paths of the menus / popups that hold an item of this action ("Tools/Terrain tools", "@map_context"), in registration order.
func paths_of(action: String) -> Array:
	var out: Array = []
	for path: String in _popups:
		var acts: Dictionary = _item_actions.get(_popups[path], {})
		if acts.values().has(action):
			out.append(path)
	return out


## The action of an item (by its text), "" = none (tests: every item of the new menus runs an action).
func item_action(path: String, text: String) -> String:
	var pop := popup(path)
	for i in pop.item_count:
		if pop.get_item_text(i) == text:
			return str((_item_actions.get(pop, {}) as Dictionary).get(pop.get_item_id(i), ""))
	return ""


func _finish(pop: PopupMenu, id: int, cb: Callable, action: String) -> void:
	var i := pop.get_item_index(id)
	pop.set_item_metadata(i, cb)
	if action != "":
		if not _item_actions.has(pop):
			_item_actions[pop] = {}
		_item_actions[pop][id] = action
	if action != "" and shortcuts != null and shortcuts.has_action(action):
		pop.set_item_shortcut(i, shortcuts.shortcut_of(action))
		pop.set_item_shortcut_disabled(i, true)  # shown, not handled: Shell dispatches the key


## The keys shown next to every action item, again (after the user rebound a key).
func refresh_shortcuts() -> void:
	for pop: PopupMenu in _item_actions:
		if not is_instance_valid(pop):
			continue
		for id: int in _item_actions[pop]:
			var act: String = _item_actions[pop][id]
			var i := pop.get_item_index(id)
			if i >= 0 and shortcuts != null and shortcuts.has_action(act):
				pop.set_item_shortcut(i, shortcuts.shortcut_of(act))
				pop.set_item_shortcut_disabled(i, true)


## Re-reads a popup's action items now (a menu opened by code, e.g. the map context menu).
func refresh(pop: PopupMenu) -> void:
	_refresh_popup(pop)


## Before a menu opens: every action item reads its action (greyed + reason, check mark, label); radio items ask their checked_cb.
func _refresh_popup(pop: PopupMenu) -> void:
	var acts: Dictionary = _item_actions.get(pop, {})
	for i in pop.item_count:
		var id := pop.get_item_id(i)
		var md = pop.get_item_metadata(i)
		if md is Dictionary and (md as Dictionary).has("checked"):
			var ccb: Callable = md["checked"]
			pop.set_item_checked(i, ccb.is_valid() and bool(ccb.call()))
		if not acts.has(id) or actions == null:
			continue
		var act: String = acts[id]
		var a := actions.available(act)
		pop.set_item_disabled(i, not a["ok"])
		pop.set_item_tooltip(i, str(a["reason"]) if not a["ok"] else "")
		if actions.is_toggle(act) and pop.is_item_checkable(i):
			pop.set_item_checked(i, actions.checked(act))


func _on_pressed(id: int, pop: PopupMenu) -> void:
	var i := pop.get_item_index(id)
	if i < 0:
		return
	var md = pop.get_item_metadata(i)
	var cb: Callable = md["cb"] if md is Dictionary else md
	if (_item_actions.get(pop, {}) as Dictionary).has(id):
		if cb.is_valid():
			cb.call()  # an action toggles its own state; the check mark is read again when the menu opens
		_refresh_popup(pop)
	elif pop.is_item_radio_checkable(i):
		if cb.is_valid():
			cb.call()
		_refresh_popup(pop)
	elif pop.is_item_checkable(i):
		pop.set_item_checked(i, not pop.is_item_checked(i))
		if cb.is_valid():
			cb.call(pop.is_item_checked(i))
	elif cb.is_valid():
		cb.call()
