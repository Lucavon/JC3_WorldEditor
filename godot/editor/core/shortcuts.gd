class_name Shortcuts
extends RefCounted
## A2: the ONE shortcut table (docs/editor-architecture.md §12.9). Every key the editor reacts to is a row here: action id, label, keys,
## context. Help > Shortcuts is generated from it, dispatchers ask `matches(id, event)` instead of hard-coding key codes, and
## `conflicts()` must stay empty (a test fails otherwise). Features add their rows with `register()` (tools: their id as context).
##
## Contexts: "global" (works anywhere the focus is not a text field), "map" (the map has the focus), a tool id such as "place"
## (only while that map tool is active; it wins over "map"), a mode ("objects", "terrain", "paint", "scatter": only in that mode, UI-4;
## it wins over "map" too), "mouse" (documentation rows for mouse gestures: never matched, never conflicting). Two key rows conflict when
## they have the same key combination and the same context, or one of them is "global". `[` and `]` match by physical key (UI-4, plan
## §5.7): the two keys right of P on any layout (on a German keyboard they are Ü and +).
##
## Keys as the user sees them: `key_text` / `first_key` / `label` name a physically matched key by what the user's layout prints on it
## (DisplayServer.keyboard_get_keycode_from_physical; tests set `layout_override`), so a German user reads "Ü", never "[". The user can
## rebind any key row (Edit > Keyboard shortcuts...): `set_keys`, kept in user://shortcuts.cfg (`load_overrides` / `save_overrides`).

const GLOBAL := "global"
const MAP := "map"
const MOUSE := "mouse"
const GAME := "game"  ## UI-8b: keys that act on the connected game (Tab, Shift+C, Alt+1/2/3); active while a provider says so
const CONTEXT_TITLES := {"global": "Anywhere", "map": "Map", "objects": "Objects mode", "terrain": "Terrain mode", "paint": "Paint mode",
	"scatter": "Scatter mode", "place": "While placing / drawing", "brush": "While brushing", "game": "While the game is connected",
	"projects": "In the project list", "mouse": "Mouse"}
## Keys matched by their place on the keyboard, not by the character they type (layout-independent).
const PHYSICAL := [KEY_BRACKETLEFT, KEY_BRACKETRIGHT]
const OVERRIDES_FILE := "user://shortcuts.cfg"
## physical keycode -> the keycode the layout types there (tests simulate a layout; empty = ask the display server).
static var layout_override: Dictionary = {}

## id, label, keys ("Ctrl+Shift+Z"; several = alternatives), context. Order = order in Help > Shortcuts.
const DEFAULTS := [
	["file.save", "Save the project", ["Ctrl+S"], "global"],
	["file.start_screen", "Projects: open, export and manage your projects", ["Ctrl+O"], "global"],
	["project.open", "Open the selected project", ["Enter"], "projects"],
	["project.close_list", "Back to the map", ["Escape"], "projects"],
	["edit.undo", "Undo", ["Ctrl+Z"], "global"],
	["edit.redo", "Redo", ["Ctrl+Y", "Ctrl+Shift+Z"], "global"],
	["edit.copy", "Copy the selection", ["Ctrl+C"], "global"],
	["edit.paste", "Paste at the mouse position", ["Ctrl+V"], "global"],
	["edit.duplicate", "Duplicate the selection", ["Ctrl+D"], "global"],
	["edit.group", "Group the selection (a new group node; world positions stay)", ["Ctrl+G"], "global"],
	["edit.ungroup", "Ungroup the selected group(s)", ["Ctrl+Shift+G"], "global"],
	["edit.delete", "Delete the selection (children go with their parent)", ["Delete"], "global"],
	["edit.select_all", "Select everything", ["Ctrl+A"], "global"],
	["edit.select_in_view", "Select everything in view", ["Ctrl+Shift+A"], "global"],
	["help.shortcuts", "Show this list", ["F1"], "global"],
	["help.search", "Search actions: every command, panel, mode and tool by name or keyword", ["F3", "Ctrl+Shift+P"], "global"],
	["edit.preferences", "Preferences (Interface scale, ...)", [], "global"],
	["game.play", "Play: save, build, install, start or sync the game", ["F5"], "global"],
	["game.play_only", "Play without building", ["Ctrl+F5"], "global"],
	["game.stop", "Stop the game", ["Shift+F5"], "global"],
	["build.build_only", "Build only", ["F7"], "global"],
	["build.show_output", "Show / hide the Output", ["Ctrl+Shift+U"], "global"],
	["build.show_problems", "Show / hide the Problems", ["Ctrl+Shift+M"], "global"],
	["view.assets_drawer", "Open the Add panel over the map (while the left panel is collapsed)", ["Ctrl+Space"], "global"],
	["view.mode_panel", "Collapse / open the left panel", ["T"], "map"],
	["view.fit_world", "Fit the whole world", ["Home"], "map"],
	["view.frame_selection", "Frame the selection (zoom to it)", ["F"], "map"],
	["view.outliner", "Show the Outliner with its filter focused", ["Ctrl+Shift+O"], "global"],
	["tool.select", "Select tool (leave placing / drawing)", ["V"], "map"],
	["tool.popup", "The current mode's tools as a menu at the mouse", ["Shift+Space"], "map"],
	["edit.deselect", "Deselect", ["Escape"], "map"],
	["edit.nudge_up", "Nudge the selection north (one grid step, 1 m without the grid)", ["Up"], "map"],
	["edit.nudge_down", "Nudge the selection south", ["Down"], "map"],
	["edit.nudge_left", "Nudge the selection west", ["Left"], "map"],
	["edit.nudge_right", "Nudge the selection east", ["Right"], "map"],
	["edit.nudge_up_big", "Nudge north, ten steps", ["Shift+Up"], "map"],
	["edit.nudge_down_big", "Nudge south, ten steps", ["Shift+Down"], "map"],
	["edit.nudge_left_big", "Nudge west, ten steps", ["Shift+Left"], "map"],
	["edit.nudge_right_big", "Nudge east, ten steps", ["Shift+Right"], "map"],
	["edit.turn_left", "Turn the selection 90 degrees anticlockwise about its centre", ["R"], "map"],
	["edit.turn_right", "Turn the selection 90 degrees clockwise", ["Shift+R"], "map"],
	["edit.snap_toggle", "Grid snap on / off (moves land on the grid; yaw turns snap to 15 degrees, Shift = free)", ["G"], "map"],
	["place.cancel", "Stop placing / cancel the curve being drawn", ["Escape"], "place"],
	["place.finish", "Finish the curve or border", ["Enter"], "place"],
	["place.back", "Remove the last point", ["BackSpace"], "place"],
	["mouse.zoom", "Zoom around the cursor", ["Wheel"], "mouse"],
	["mouse.pan", "Pan the map", ["Middle or right drag"], "mouse"],
	["mouse.select", "Select / move (a click selects, a drag of 4+ px moves; roads and rails are clicked on their line)", ["Left click / drag"], "mouse"],
	["mouse.toggle", "Add or remove one entity from the selection", ["Ctrl or Shift + click"], "mouse"],
	["mouse.box", "Box select (Ctrl or Shift adds)", ["Drag on empty map"], "mouse"],
	["mouse.properties", "Open the property window", ["Double click"], "mouse"],
	["mouse.snap", "Snap a yaw drag to 15 degrees / a height drag to 1 m (with the grid on: Shift frees them)", ["Shift + drag"], "mouse"],
	["mouse.duplicate", "Drag a copy: hold Alt when you start the drag (a selection of several copies all of it)", ["Alt + drag"], "mouse"],
	["mouse.height", "Type a height: double-click the \"y\" readout beside the height handle", ["Double click on y"], "mouse"],
	["mouse.vertex", "Border point: insert on an edge / remove a vertex", ["Shift + click"], "mouse"],
]

## [{id, label, keys: Array[String], context}], in registration order.
var _rows: Array = []
var _by_id: Dictionary = {}
var _parsed: Dictionary = {}  # id -> Array of {keycode, ctrl, shift, alt}
var _defaults: Dictionary = {}  # id -> the keys it was registered with (Reset)
var overrides_path := ""  ## where set_keys keeps the user's keys ("" = not kept)
## UI-8b: Callables () -> Array of context names active now (GameControls: ["game"] while a game is connected). The shell's and the
## map's key dispatch put them before "global" / "map", so a narrower context wins.
var context_providers: Array = []


func _init() -> void:
	for d: Array in DEFAULTS:
		register(d[0], d[1], d[2], d[3])


## The extra contexts active now (see context_providers).
func active_contexts() -> Array:
	var out: Array = []
	for cb: Callable in context_providers:
		if cb.is_valid():
			out.append_array(cb.call())
	return out


## Adds a row. A duplicate id is refused (false, with an error): ids are the contract between the table and its dispatchers.
func register(id: String, label: String, keys: Array, context: String = GLOBAL) -> bool:
	if _by_id.has(id):
		push_error("Shortcuts.register: duplicate action id %s" % id)
		return false
	var row := {"id": id, "label": label, "keys": keys.duplicate(), "context": context}
	_rows.append(row)
	_by_id[id] = row
	_defaults[id] = keys.duplicate()
	_parse_row(row)
	if _user_keys.has(id):  # the user rebound it before the feature registered its row
		set_keys(id, _user_keys[id], false)
	return true


func _parse_row(row: Dictionary) -> void:
	var combos: Array = []
	if row["context"] != MOUSE:
		for k: String in row["keys"]:
			var p := parse(k)
			if p.is_empty():
				push_error("Shortcuts: cannot read key '%s' of %s" % [k, row["id"]])
				continue
			combos.append(p)
	_parsed[row["id"]] = combos


# --- the user's own keys -------------------------------------------------------------------------

var _user_keys: Dictionary = {}  # id -> keys the user chose (also for rows registered later)


## Rebinds an action's keys (canonical texts, "Ctrl+Shift+K"; [] = no key). Kept in overrides_path when `keep`.
func set_keys(id: String, keys: Array, keep: bool = true) -> void:
	if not _by_id.has(id):
		return
	_by_id[id]["keys"] = keys.duplicate()
	_parse_row(_by_id[id])
	if keep:
		if keys == _defaults.get(id, []):
			_user_keys.erase(id)
		else:
			_user_keys[id] = keys.duplicate()
		save_overrides()


func default_keys(id: String) -> Array:
	return (_defaults.get(id, []) as Array).duplicate()


func is_rebound(id: String) -> bool:
	return _by_id.has(id) and _by_id[id]["keys"] != _defaults.get(id, [])


## Reads the user's keys (rows registered later pick theirs up in register()).
func load_overrides(path: String = OVERRIDES_FILE) -> void:
	overrides_path = path
	_user_keys = {}
	var cf := ConfigFile.new()
	if cf.load(path) != OK:
		return
	for id: String in cf.get_section_keys("keys") if cf.has_section("keys") else PackedStringArray():
		_user_keys[id] = cf.get_value("keys", id, [])
		if _by_id.has(id):
			set_keys(id, _user_keys[id], false)


func save_overrides() -> void:
	if overrides_path == "":
		return
	var cf := ConfigFile.new()
	for id: String in _user_keys:
		cf.set_value("keys", id, _user_keys[id])
	cf.save(overrides_path)


func has_action(id: String) -> bool:
	return _by_id.has(id)


func rows() -> Array:
	return _rows


func rows_of(context: String) -> Array:
	return _rows.filter(func(r: Dictionary) -> bool: return r["context"] == context)


func contexts() -> Array:
	var out: Array = []
	for r: Dictionary in _rows:
		if not out.has(r["context"]):
			out.append(r["context"])
	return out


## The keys of an action as shown to the user, in the user's layout: "Ctrl+Y / Ctrl+Shift+Z" ("" for an unknown id).
func key_text(id: String) -> String:
	if not _by_id.has(id):
		return ""
	return " / ".join((_by_id[id]["keys"] as Array).map(func(k: String) -> String: return label(k)))


## The first key of an action ("Ctrl+Z"; "Ü" for a physical `[` on a German layout), for menu items and tooltips.
func first_key(id: String) -> String:
	return label(str(_by_id[id]["keys"][0])) if _by_id.has(id) and not (_by_id[id]["keys"] as Array).is_empty() else ""


## A key text as the user's keyboard shows it: "Shift+[" -> "Shift+Ü" on a German layout; mouse texts stay as they are.
static func label(text: String) -> String:
	var p := parse(text)
	if p.is_empty():
		return text
	return combo_text(p, true)


## The keycode the user's layout types on this physical key (a physically matched key is shown by it).
static func layout_keycode(physical: Key) -> Key:
	if layout_override.has(physical):
		return layout_override[physical]
	if DisplayServer.get_name() == "headless":
		return physical
	var k := DisplayServer.keyboard_get_keycode_from_physical(physical)
	return k if k != KEY_NONE else physical


## True when the key event is one of the action's keys (press events only; echo is the dispatcher's business).
func matches(id: String, event: InputEvent) -> bool:
	if not (event is InputEventKey) or not _parsed.has(id):
		return false
	for p: Dictionary in _parsed[id]:
		if _same(p, event):
			return true
	return false


## The first action of the given contexts (default: global + map) whose key this event is; "" = none. A context earlier in the
## list wins, so a tool's context listed first beats "map".
func action_for(event: InputEvent, contexts_: Array = [GLOBAL, MAP]) -> String:
	for c: String in contexts_:
		for r: Dictionary in _rows:
			if r["context"] == c and matches(r["id"], event):
				return r["id"]
	return ""


## [[id_a, id_b, "Ctrl+Z"], ...] for every pair of key rows that fight over a key (see the class comment). Empty = fine.
func conflicts() -> Array:
	var out: Array = []
	for i in _rows.size():
		var a: Dictionary = _rows[i]
		if a["context"] == MOUSE:
			continue
		for j in range(i + 1, _rows.size()):
			var b: Dictionary = _rows[j]
			if b["context"] == MOUSE or not (a["context"] == b["context"] or a["context"] == GLOBAL or b["context"] == GLOBAL):
				continue
			for ka: String in a["keys"]:
				for kb: String in b["keys"]:
					if canonical(ka) == canonical(kb):
						out.append([a["id"], b["id"], canonical(ka)])
	return out


# --- key strings -----------------------------------------------------------------------------

const _KEY_NAMES := {"escape": KEY_ESCAPE, "esc": KEY_ESCAPE, "enter": KEY_ENTER, "return": KEY_ENTER, "backspace": KEY_BACKSPACE,
	"delete": KEY_DELETE, "del": KEY_DELETE, "home": KEY_HOME, "end": KEY_END, "tab": KEY_TAB, "space": KEY_SPACE,
	"up": KEY_UP, "down": KEY_DOWN, "left": KEY_LEFT, "right": KEY_RIGHT, "pageup": KEY_PAGEUP, "pagedown": KEY_PAGEDOWN,
	"[": KEY_BRACKETLEFT, "]": KEY_BRACKETRIGHT, ",": KEY_COMMA, ".": KEY_PERIOD, "comma": KEY_COMMA, "period": KEY_PERIOD,
	"bracketleft": KEY_BRACKETLEFT, "bracketright": KEY_BRACKETRIGHT}


## "Ctrl+Shift+Z" -> {keycode, ctrl, shift, alt}; {} when it is not a key (empty, unknown name).
static func parse(text: String) -> Dictionary:
	var out := {"keycode": KEY_NONE, "ctrl": false, "shift": false, "alt": false}
	var parts := text.split("+", false)
	if parts.is_empty():
		return {}
	for i in parts.size():
		var p := parts[i].strip_edges()
		var low := p.to_lower()
		if i < parts.size() - 1:
			match low:
				"ctrl", "cmd":
					out["ctrl"] = true
				"shift":
					out["shift"] = true
				"alt":
					out["alt"] = true
				_:
					return {}
		elif _KEY_NAMES.has(low):
			out["keycode"] = _KEY_NAMES[low]
		elif p.length() == 1 or (low.begins_with("f") and low.substr(1).is_valid_int()):
			var code := OS.find_keycode_from_string(p)
			if code == KEY_NONE:
				return {}
			out["keycode"] = code
		else:
			return {}
	return out


## One spelling per key combination: "Ctrl+Shift+Z" (modifier order Ctrl, Shift, Alt; names as in KEY_NAMES' display form).
static func canonical(text: String) -> String:
	var p := parse(text)
	return "" if p.is_empty() else combo_text(p)


## "Ctrl+Shift+Z". `shown` = as the user's layout prints a physically matched key (labels); false = the canonical text (conflicts).
static func combo_text(p: Dictionary, shown: bool = false) -> String:
	var s := ""
	if p["ctrl"]:
		s += "Ctrl+"
	if p["shift"]:
		s += "Shift+"
	if p["alt"]:
		s += "Alt+"
	var kc: Key = p["keycode"]
	if shown and PHYSICAL.has(kc):
		kc = layout_keycode(kc)
	var name := OS.get_keycode_string(kc)
	return s + (_GLYPHS.get(name, name) if shown else name)


## Key names Godot spells out that read better as their glyph.
const _GLYPHS := {"Comma": ",", "Period": ".", "BracketLeft": "[", "BracketRight": "]", "Plus": "+", "Minus": "-", "Numbersign": "#"}


## The canonical key text of a key event ("Ctrl+K"; a physically matched bracket key as "[" / "]"), for rebinding.
static func event_text(e: InputEventKey) -> String:
	var kc: Key = e.keycode
	if PHYSICAL.has(e.physical_keycode) and kc != e.physical_keycode and not (kc >= KEY_A and kc <= KEY_Z):
		kc = e.physical_keycode
	return combo_text({"keycode": kc, "ctrl": e.is_command_or_control_pressed(), "shift": e.shift_pressed, "alt": e.alt_pressed})


static func _same(p: Dictionary, e: InputEventKey) -> bool:
	var key_ok: bool = e.keycode == p["keycode"] or (PHYSICAL.has(p["keycode"]) and e.physical_keycode == p["keycode"])
	return key_ok and e.is_command_or_control_pressed() == p["ctrl"] and e.shift_pressed == p["shift"] and e.alt_pressed == p["alt"]


## A Godot Shortcut resource for menu items (display only: the menu disables it so keys are dispatched in one place).
func shortcut_of(id: String) -> Shortcut:
	var sc := Shortcut.new()
	for p: Dictionary in _parsed.get(id, []):
		var ev := InputEventKey.new()
		ev.keycode = layout_keycode(p["keycode"]) if PHYSICAL.has(p["keycode"]) else p["keycode"]  # the menu shows the user's key
		ev.ctrl_pressed = p["ctrl"]
		ev.shift_pressed = p["shift"]
		ev.alt_pressed = p["alt"]
		sc.events.append(ev)
	return sc
