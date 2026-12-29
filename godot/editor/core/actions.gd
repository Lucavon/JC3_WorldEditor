class_name Actions
extends RefCounted
## UI-1a: the one action model (docs/work-plans/ui-redesign.md §3 rule 2). Every command the user can give has an id here (the same id as its
## row in the Shortcuts table, when it has a key), a label, an optional icon, a handler, and two optional questions every surface asks:
##   available() -> "" (fine) or the reason it cannot run now ("Needs the game: start it with ▶ Play"); a bool works too
##   checked()   -> bool, for toggles (menu check marks, pressed buttons)
##   pending()   -> bool, UI-4: a tool that holds uncommitted work (a stamp ghost): the palette shows a dot
## Menus, toolbar buttons, the overflow "»" menus and (UI-9) the command search all read these, so an item is greyed with the same reason
## everywhere. Surfaces refresh when `changed` fires (`notify()`) and when they open (menus) or on the shell's refresh tick (buttons).
## Plain data + Callables only: no UI classes (core rule 1.1).

signal changed

var shortcuts: Shortcuts
## (id) -> "" or why no action of this kind runs now, whatever the action itself says: the shell's, while a page covers the map (Shell.add_page).
var gate := Callable()
var _defs: Dictionary = {}  # id -> {label, tooltip, icon, handler, available, checked, keywords, from_keys}


func _init(p_shortcuts: Shortcuts = null) -> void:
	shortcuts = p_shortcuts


## Defines (or completes) an action. opts: icon, tooltip, available (Callable), checked (Callable), keywords (Array), from_keys (bool:
## false = its key is dispatched elsewhere, e.g. undo by the WindowManager). Calling it again for the same id merges the new fields.
func define(id: String, label: String, handler: Callable, opts: Dictionary = {}) -> void:
	var d: Dictionary = _defs.get(id, {"label": "", "tooltip": "", "icon": "", "handler": Callable(), "available": Callable(),
		"checked": Callable(), "pending": Callable(), "keywords": [], "from_keys": true})
	if label != "":
		d["label"] = label
	if handler.is_valid():
		d["handler"] = handler
	for k: String in opts:
		d[k] = opts[k]
	_defs[id] = d


## Only the handler (the shell's old bind_action): the label comes from the Shortcuts row until a surface or define() names it.
func bind(id: String, handler: Callable, from_keys: bool = true) -> void:
	define(id, "", handler, {"from_keys": from_keys})


func has(id: String) -> bool:
	return _defs.has(id)


func has_handler(id: String) -> bool:
	return _defs.has(id) and (_defs[id]["handler"] as Callable).is_valid()


func ids() -> Array:
	return _defs.keys()


func from_keys(id: String) -> bool:
	return bool(_defs.get(id, {}).get("from_keys", true))


## The short label of menus and buttons ("Save"); falls back to the Shortcuts row's text, then the id.
func label(id: String) -> String:
	var l: String = str(_defs.get(id, {}).get("label", ""))
	if l != "":
		return l
	for r: Dictionary in (shortcuts.rows() if shortcuts != null else []):
		if r["id"] == id:
			return str(r["label"])
	return id


## Changes the label at run time ("Undo Move 3 objects in Test island").
func set_label(id: String, text: String) -> void:
	if _defs.has(id):
		_defs[id]["label"] = text
		changed.emit()


func icon(id: String) -> String:
	return str(_defs.get(id, {}).get("icon", ""))


func keywords(id: String) -> Array:
	return _defs.get(id, {}).get("keywords", [])


## The key text of the action ("Ctrl+S"; "" without a key).
func key(id: String) -> String:
	return shortcuts.first_key(id) if shortcuts != null else ""


## The gate's reason ("" = it lets the action through).
func gated(id: String) -> String:
	return str(gate.call(id)) if gate.is_valid() else ""


## {ok: bool, reason: String}. No available() = always fine; no handler = not available.
func available(id: String) -> Dictionary:
	if not has_handler(id):
		return {"ok": false, "reason": "Not available in this window"}
	var shut := gated(id)
	if shut != "":
		return {"ok": false, "reason": shut}
	var cb: Callable = _defs[id]["available"]
	if not cb.is_valid():
		return {"ok": true, "reason": ""}
	var r = cb.call()
	if r is bool:
		return {"ok": r, "reason": ""}
	if r is Dictionary:
		return {"ok": bool(r.get("ok", false)), "reason": str(r.get("reason", ""))}
	return {"ok": str(r) == "", "reason": str(r)}


func is_toggle(id: String) -> bool:
	return _defs.has(id) and (_defs[id]["checked"] as Callable).is_valid()


func checked(id: String) -> bool:
	return is_toggle(id) and bool((_defs[id]["checked"] as Callable).call())


## UI-4: the action's tool holds pending work (no pending() = false).
func pending(id: String) -> bool:
	var cb: Callable = _defs.get(id, {}).get("pending", Callable())
	return cb.is_valid() and bool(cb.call())


## The tooltip every surface shows: the reason first when it cannot run, then the description, then the key in brackets.
## "Needs the game: start it with ▶ Play. Centre the map on the game camera (Shift+C)"
func tooltip(id: String) -> String:
	var desc: String = str(_defs.get(id, {}).get("tooltip", ""))
	if desc == "":
		desc = label(id)
	var k := key(id)
	var t := desc + (" (%s)" % k if k != "" else "")
	var a := available(id)
	if not a["ok"] and str(a["reason"]) != "":
		t = str(a["reason"]) + "\n" + t
	return t


## Runs the action when it is available; false when it is not (or has no handler).
func run(id: String) -> bool:
	if not available(id)["ok"]:
		return false
	(_defs[id]["handler"] as Callable).call()
	changed.emit()
	return true


## Something the availability or check marks depend on changed (the selection, the game link ...): surfaces refresh.
func notify() -> void:
	changed.emit()
