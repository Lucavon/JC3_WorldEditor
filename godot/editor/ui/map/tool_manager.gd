class_name ToolManager
extends RefCounted
## Exactly one active MapTool; the default is the SelectTool. `set_tool(null)` returns to Select. Tools with a key (`tool.<id>` rows in the
## Shortcuts table, V = select) are registered by id. UI-4 (plan §3 rule 12, §4.4): with `modes` set, a tool's key only works in the tool's
## own mode (R is Raise in Terrain, the selection's turn in Objects), and Esc never changes a registered tool: the tool uses it first
## (cancel the stroke / ghost), else it clears the selection. A transient tool (placing, drawing a curve) is its session: Esc ends it.

signal tool_changed(id: String)

var map: MapView
var select: MapTool  ## the default tool
var active: MapTool
var _registered: Dictionary = {}  # id -> MapTool (tools with a key; transient place / draw tools are not)
var _finish_cb: Dictionary = {}  # MapTool -> the Callable connected to its `finished` (kept: a fresh bind() does not compare equal)
var modes: EditorModes  ## UI-4 (null in a bare map: every key works, Esc still never changes the tool)


func setup(p_map: MapView, default_tool: MapTool) -> void:
	map = p_map
	select = default_tool
	active = default_tool
	register(default_tool)
	default_tool.activate(map)


## Makes a tool reachable by id and by its `tool.<id>` shortcut.
func register(t: MapTool) -> void:
	_registered[t.id] = t


func registered_ids() -> Array:
	return _registered.keys()


func tool_of(id: String) -> MapTool:
	return _registered.get(id)


## The registered tools of a mode, in registration order.
func tools_of(mode: String) -> Array:
	return _registered.values().filter(func(t: MapTool) -> bool: return t.mode == mode)


func is_default() -> bool:
	return active == select


func active_id() -> String:
	return active.id


## Activates a tool (null = the select tool). The previous one is deactivated first.
func set_tool(t: MapTool) -> void:
	if t == null:
		t = select
	if t == active:
		return
	var old := active
	_disconnect_finished(old)
	active = t
	old.deactivate(map)
	_connect_finished(t)
	t.activate(map)
	map.queue_redraw()
	map.mouse_default_cursor_shape = t.cursor_shape() as Control.CursorShape
	tool_changed.emit(t.id)


func set_tool_by_id(id: String) -> bool:
	if not _registered.has(id):
		return false
	set_tool(_registered[id])
	return true


## Back to Select.
func reset() -> void:
	set_tool(null)


## A map event: the active tool first; then a tool key of the current mode; Esc that the tool did not use clears the selection (it never
## changes the tool). True = consumed.
func input(event: InputEvent) -> bool:
	if active.input(map, event):
		return true
	if event is InputEventKey and event.pressed and not event.echo:
		if map.shortcuts.matches("tool.select", event) and not is_default():
			reset()
			return true
		for id: String in _registered:
			var t: MapTool = _registered[id]
			if id != select.id and (modes == null or t.mode == modes.current) and map.shortcuts.has_action("tool." + id) 					and map.shortcuts.matches("tool." + id, event):
				set_tool(t)
				return true
		if event.keycode == KEY_ESCAPE:
			if not is_default() and not _registered.has(active.id):
				reset()  # a transient tool (placing, drawing a curve) IS its session: Esc cancels the session, so it ends
				return true
			if map.selection != null and not map.selection.is_empty():
				map.selection.clear()
				return true
	return false


func _connect_finished(t: MapTool) -> void:
	if _finish_cb.has(t):
		return
	var cb := _on_finished.bind(t)
	_finish_cb[t] = cb
	t.finished.connect(cb)


func _disconnect_finished(t: MapTool) -> void:
	if _finish_cb.has(t):
		t.finished.disconnect(_finish_cb[t])
		_finish_cb.erase(t)


func _on_finished(t: MapTool) -> void:
	if active == t:
		reset()
