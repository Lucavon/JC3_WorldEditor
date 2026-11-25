class_name MapTool
extends RefCounted
## One mode of the map (docs/editor-architecture.md §12.3): Select, place, draw a curve, brush, pick. The ToolManager keeps exactly
## one active; MapView hands it every input event after its own navigation (wheel zoom, middle / right pan, Home, F).
## A tool edits the Document through commands and the Selection; it never talks to the game link.
##
## UI-3: every tool DECLARES itself (docs/work-plans/ui-redesign.md §5.1); the generic Tool panel, the settings bar and the status bar
## render the declaration, so no panel code branches on a tool. All methods have defaults; a tool overrides what it has.

## The tool ended itself (a placement was stopped, a curve was finished): the ToolManager returns to Select.
signal finished
## status() changed (a stage, a count, a value): the status bar and the Tool panel's subtitle re-read it.
signal status_changed
## property_sets() changed (another sub-mode): the Tool panel rebuilds its sections.
signal sets_changed

var id := ""  ## "select", "place", "draw_curve", "raise", "paint", ...
var mode := "objects"  ## UI-4: the mode whose palette lists it (EditorModes: objects, terrain, paint, scatter); activating it enters that mode


## Called when the tool becomes active.
func activate(_map: MapView) -> void:
	pass


## Called when another tool takes over (Esc, a palette button, a key). Must leave no half-done command behind.
func deactivate(_map: MapView) -> void:
	pass


## True = the event was consumed (the map accepts it).
func input(_map: MapView, _event: InputEvent) -> bool:
	return false


## Overlay, drawn after all layers.
func draw(_map: MapView) -> void:
	pass


## Status text while the tool is active ("" = none). UI-3: the status bar shows key_hints(); hint() stays for the old callers.
func hint() -> String:
	return " · ".join(key_hints({}).map(func(h: Array) -> String: return "%s %s" % [h[0], h[1]]))


## Control.CursorShape of the map while the tool is active.
func cursor_shape() -> int:
	return Control.CURSOR_ARROW


## Level design marker clicks: true when the press in progress hit nothing and has not moved (only the select tool says yes).
func is_empty_click() -> bool:
	return false


# --- the declaration (UI-3) ---------------------------------------------------------------------------

## The tool's name ("Flatten").
func title() -> String:
	return id.capitalize()


## An EditorIcons id ("terrain_flatten").
func icon() -> String:
	return "tool_select"


## ONE line (<= 90 characters) under the Tool panel's title.
func help() -> String:
	return ""


## Longer help, shown collapsed under "About this tool" ("" = none).
func about() -> String:
	return ""


## Search words for the Assets search and F3 ("level", "plateau").
func keywords() -> Array:
	return []


## Handbook page anchor ("09-brushes.md#flatten"; "" = none).
func help_page() -> String:
	return ""


## The settings it shows, in display order: SetRefs {"set": PropertySource, "hide": [names], "labels": {name: label},
## "bar": {name: priority}, "collapsed": bool}. Sets are ToolProps (tool settings) or EntitySources (island data the tool writes into).
func property_sets() -> Array:
	return []


## Action ids in the Tool panel's ⋯ menu ("terrain.reset_sculpt").
func actions() -> Array:
	return []


## UI-4: action ids shown as a row of buttons under the tool's sections (the Stamp tool: Commit, Cancel, Fit to selection, Make this a
## Pad); they may change with the tool's state (emit sets_changed).
func panel_actions() -> Array:
	return []


## The tool's modifier map: [["Drag", "flatten"], ["Alt+click", "pick height"], ...] for the held modifiers `mods` {shift, ctrl, alt}.
func key_hints(_mods: Dictionary) -> Array:
	return []


## A live one-liner: stage, count, value ("Drawing road · 5 points · loop"); "" = none.
func status() -> String:
	return ""


## Cursor readout for the status bar at world X/Z ("height 539 m · slope 24°"); "" = the map's own (ground).
func readout(_world: Vector2) -> String:
	return ""


## True while it holds uncommitted work (a ghost, a half-drawn curve): the palette shows a dot.
func pending() -> bool:
	return false


## A `pick` descriptor's eyedropper was pressed: the next click on the map fills that setting (default: nothing to pick).
func begin_pick(_set: PropertySource, _name: String) -> void:
	pass


## Runs a key through the SetRefs in display order: the first set that declares the action (key_step) owns it (plan §5.7). True = used.
## UI-9: whether one of this tool's sets owns the key action (run_set_key would act on it).
func has_set_key(action: String) -> bool:
	for ref: Dictionary in property_sets():
		var s = ref.get("set")
		if s is ToolProps:
			for ka: Array in (s as ToolProps).key_actions():
				if ka[0] == action and not (ref.get("hide", []) as Array).has(ka[1]):
					return true
	return false


func run_set_key(action: String) -> bool:
	for ref: Dictionary in property_sets():
		var s = ref.get("set")
		if s is ToolProps:
			for ka: Array in (s as ToolProps).key_actions():
				if ka[0] == action and not (ref.get("hide", []) as Array).has(ka[1]):
					(s as ToolProps).step(ka[1], ka[2])
					return true
	return false
