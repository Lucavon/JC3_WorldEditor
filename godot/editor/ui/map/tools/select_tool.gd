class_name SelectTool
extends MapTool
## The default tool: click selects (Ctrl / Shift toggles one), a drag on empty space box-selects, a drag on an entity moves it (the whole
## selection when it is part of a multi-selection), the yaw ring / height handle and the border points of a selected region drag
## their own property. A press must move DRAG_MIN_PX before anything drags, so a click never nudges. Roads, rails and the other
## curves are picked by their line; their handles sit on the line (MapGizmos anchors). Keys: Ctrl+C / V / D copy, paste, duplicate,
## Ctrl+A everything, Ctrl+Shift+A everything in view, Delete, Esc deselects (all through the Shortcuts table and SelectionOps).
## Every drag is one Document interaction (begin when the press has moved DRAG_MIN_PX, end on release; Esc cancels it): one undo step per
## layer, named ("Move House 1", "Move 3 objects"), however many motion events it had.

const DRAG_MIN_PX := 4.0

enum Intent { NONE, ENTITY, GROUP, GIZMO, VERTEX, BOX, LAYER, RESIZE }

var _intent := Intent.NONE
var _dragging := false  ## the press has moved DRAG_MIN_PX
var _press := Vector2.ZERO  ## screen
var _press_world := Vector2.ZERO
var _entity := ""
var _entity_origin := Vector2.ZERO  ## world X/Z of the entity at the press
var _group_origin: Dictionary = {}  ## id -> world X/Z at the press
var _group_serial := 0
var _box_to := Vector2.ZERO
var _box_add := false
var _layer: MapLayer = null  ## Intent.LAYER: the layer whose thing is under the press (VE: a vanilla object)
var _layer_name := ""


func _init() -> void:
	id = "select"


func hint() -> String:
	return "Click select · Drag move · Alt+drag copy · Double-click properties · Wheel zoom · Right drag pan · F1 all keys"


func input(map: MapView, event: InputEvent) -> bool:
	if event is InputEventMouseMotion:
		var over := map.boxes.cursor(event.position) if _intent in [Intent.NONE, Intent.RESIZE] else -1
		map.mouse_default_cursor_shape = (over if over >= 0 else cursor_shape()) as Control.CursorShape
		return _motion(map, event)
	if event is InputEventMouseButton and event.button_index == MOUSE_BUTTON_LEFT:
		if event.pressed:
			return _press_at(map, event)
		return _release(map)
	if event is InputEventKey and event.pressed:
		return _key(map, event)
	return false


# --- press / motion / release ---------------------------------------------------------------------

func _press_at(map: MapView, e: InputEventMouseButton) -> bool:
	map.grab_focus()
	_end_drag(map, false)
	_reset()
	_press = e.position
	_press_world = map.screen_to_world(e.position)
	var sel := map.selection
	var on_edge := map.boxes.side_at(e.position) != Vector2i.ZERO and not e.double_click  # (the readout may lie over a box's edge: a drag there resizes)
	if map.gizmos.height_readout_rect().has_point(e.position) and not on_edge:  # SN: the "y" readout: a click leaves the selection alone, a double click types the height
		if e.double_click:
			map.gizmos.edit_height()
		return true
	if e.double_click:  # a double click selects what is there (nothing = clear) and opens its property window
		if map.handles.unjoin_at(e.position):  # (on a joined point of the selected line, or the line next to it: unjoin)
			return true
		var id_: String = map.pick(e.position)
		sel.set_single(id_)
		if id_ != "":
			map.open_properties_requested.emit(id_)
		return true
	if map.gizmos.press(e.position):  # one entity: yaw ring / height handle; several: the group ring
		_intent = Intent.GIZMO
		return true
	_map_ref = map
	var handle := map.handles.press(e)
	if handle == "edit":
		return true
	if handle == "drag":
		_intent = Intent.VERTEX
		return true
	if not _modifier(e) and map.boxes.press(e.position):  # an edge or corner of the selected box
		_intent = Intent.RESIZE
		return true
	var hit: Dictionary = map.pick_hit(e.position)
	var id_: String = hit["id"]
	if id_ == "" and not _modifier(e):  # VE (w-objects hunk): a layer's thing under the press (a vanilla object): nothing changes
		for i in range(map.layers.size() - 1, -1, -1):  # yet; a click describes it (_release), a drag makes it an entity (_motion)
			var l: MapLayer = map.layers[i]
			if l.visible and l.hit(map, e.position) != "":
				_intent = Intent.LAYER
				_layer = l
				_layer_name = l.hit(map, e.position)
				return true
	if id_ != "" and _modifier(e):
		sel.toggle(id_)
		return true
	if id_ != "" and sel.size() > 1 and sel.has(id_):
		_start_group(map)
		return true
	if id_ == "":
		_intent = Intent.BOX
		_box_to = e.position
		_box_add = _modifier(e)
		if not _box_add:
			sel.set_single("")
		return true
	sel.set_single(id_)
	if map.boxes.press(e.position):  # a box is picked by its outline: the same drag resizes it
		_intent = Intent.RESIZE
		return true
	if Curves.is_curve(map.doc, id_):  # the handles sit on the line, where it was clicked
		map.gizmos.anchors[id_] = ShapeHandles.nearest_on_line(map, id_, e.position)["point"]
	var kind_ := map.doc.get_entity(id_).kind
	if (hit["layer"] is EntityLayer and kind_ != "layer") or (hit["layer"] is PolygonLayer and kind_ == "settlement"):  # SL: a settlement drags whole, children too
		_intent = Intent.ENTITY
		_entity = id_
		_entity_origin = map.doc.world_pos(id_)
	return true


## The press in progress hit nothing (no entity, handle, gizmo or layer thing) and has not moved: a click on empty map.
func is_empty_click() -> bool:
	return _intent == Intent.BOX and not _dragging


func _motion(map: MapView, e: InputEventMouseMotion) -> bool:
	if _intent == Intent.NONE:
		return false
	if not _dragging:
		if _press.distance_to(e.position) < DRAG_MIN_PX:
			return true
		_dragging = true
		if _intent == Intent.LAYER:
			_activate_layer(map)
		elif _intent != Intent.BOX:
			map.doc.begin_interaction(_drag_label(map))
			if e.alt_pressed and (_intent == Intent.ENTITY or _intent == Intent.GROUP):
				_drag_copy(map)  # SN: Alt+drag moves a copy; the copy and its move are the one undo step
	var w := map.screen_to_world(e.position)
	match _intent:
		Intent.GIZMO:
			map.gizmos.motion(e.position, Snapping.yaw_snaps(map.snap.on, e.shift_pressed or Input.is_key_pressed(KEY_SHIFT)))
		Intent.VERTEX:
			map.handles.motion(w)
		Intent.RESIZE:
			map.boxes.motion(w, map.snap.step if map.snap.on else BoxShape.FREE_STEP, e.alt_pressed)
		Intent.GROUP:
			_move_group(map, w - _press_world)
		Intent.ENTITY:
			if map.doc.has_entity(_entity):
				var d := Snapping.snap_drag(_entity_origin, w - _press_world, map.snap.step, map.snap.on)
				MoveRules.move(map.doc, _entity, map.doc.local_from_world(_entity, _entity_origin + d))
		Intent.BOX:
			_box_to = e.position
	map.queue_redraw()
	return true


func _release(map: MapView) -> bool:
	map.handles.finish_drag()
	if _dragging:
		map.gizmos.finish_drag()
	_end_drag(map, false)
	map.gizmos.release()
	map.handles.release()
	map.boxes.release()
	if _intent == Intent.BOX and _dragging:
		select_in_rect(map, Rect2(_press, _box_to - _press).abs(), _box_add)
	if _intent == Intent.LAYER and not _dragging:  # a click: deselect, then the layer says what is there (no document change)
		map.selection.set_single("")
		_layer.describe(map, _press)
	var was := _intent != Intent.NONE
	_reset()
	map.queue_redraw()
	return was


## VE: the press on a layer's thing became a drag: one interaction makes the entity (activate) and moves it (as Intent.ENTITY).
## Nothing to make after all: an ordinary box selection from the press.
func _activate_layer(map: MapView) -> void:
	map.doc.begin_interaction("Move %s" % _layer_name)
	var aid := _layer.activate(map, _press)
	if aid == "" or not map.doc.has_entity(aid):
		map.doc.end_interaction()
		_intent = Intent.BOX
		_box_to = _press
		_box_add = false
		map.selection.set_single("")
		return
	map.selection.set_single(aid)
	_intent = Intent.ENTITY
	_entity = aid
	_entity_origin = map.doc.world_pos(aid)


## What the undo step of the running drag is called.
func _drag_label(map: MapView) -> String:
	var doc := map.doc
	match _intent:
		Intent.ENTITY:
			return "Move %s" % doc.display_name(_entity)
		Intent.GROUP:
			return "Move %d objects" % _group_origin.size()
		Intent.GIZMO:
			var id_ := map.selection.primary
			if map.gizmos.mode == MapGizmos.Drag.GROUP:
				return "Turn %d objects" % map.selection.roots(doc).size()
			return ("Turn %s" if map.gizmos.mode == MapGizmos.Drag.YAW else "Change height of %s") % doc.display_name(id_)
		Intent.VERTEX:
			return "Move point of %s" % doc.display_name(map.selection.primary)
		Intent.RESIZE:
			return "Resize %s" % doc.display_name(map.selection.primary)
	return "Drag"


## Closes the drag's interaction (cancel = undo what it did and record nothing).
func _end_drag(map: MapView, cancel: bool) -> void:
	if not map.doc.in_interaction() or not _dragging:
		return
	if cancel:
		map.doc.cancel_interaction()
	else:
		map.doc.end_interaction()


func _reset() -> void:
	_intent = Intent.NONE
	_dragging = false
	_entity = ""
	_group_origin = {}
	_layer = null


func _modifier(e: InputEventWithModifiers) -> bool:
	return e.ctrl_pressed or e.shift_pressed or e.meta_pressed


func _start_group(map: MapView) -> void:
	_intent = Intent.GROUP
	_group_origin = {}
	for id_: String in map.selection.roots(map.doc):
		if map.doc.has_pos(id_):
			_group_origin[id_] = map.doc.world_pos(id_)
	_group_serial += 1


## Moves every selected root so that it is `delta` (world X/Z) from where the group drag began: one undo step per layer.
func _move_group(map: MapView, delta: Vector2) -> void:
	var cmds: Array = []
	if map.snap.on and map.selection.primary in _group_origin:  # the grid snaps the primary; the others keep their layout around it
		delta = Snapping.snap_drag(_group_origin[map.selection.primary], delta, map.snap.step, true)
	for id_: String in _group_origin:
		if map.doc.has_entity(id_):
			cmds.append_array(MoveRules.commands_for(map.doc, id_, map.doc.local_from_world(id_, _group_origin[id_] + delta), false))
	map.doc.execute_batch(cmds, "Move selection", "gmove:%d" % _group_serial)


# --- keys ------------------------------------------------------------------------------------------

func _key(map: MapView, e: InputEventKey) -> bool:
	var sc := map.shortcuts
	var doc := map.doc
	var sel := map.selection
	if sc.matches("edit.copy", e):
		SelectionOps.copy(doc, sel)
	elif sc.matches("edit.paste", e):
		SelectionOps.paste_at(doc, sel, map.cursor_world)
	elif sc.matches("edit.duplicate", e):
		SelectionOps.duplicate_selection(doc, sel, map.scale_px)
	elif sc.matches("edit.select_all", e):
		SelectionOps.select_all(doc, sel)
	elif sc.matches("edit.select_in_view", e):
		select_in_rect(map, Rect2(Vector2.ZERO, map.size))
	elif sc.matches("edit.group", e):
		SelectionOps.group(doc, sel)
	elif sc.matches("edit.ungroup", e):
		SelectionOps.ungroup(doc, sel)
	elif sc.matches("edit.delete", e):
		if not map.handles.delete_hovered(map.get_local_mouse_position()):
			SelectionOps.delete(doc, sel)
	elif _transform_key(map, e):
		pass
	elif sc.matches("edit.deselect", e) and _intent != Intent.NONE and _dragging:  # Esc during a drag: back to where it started
		_end_drag(map, true)
		map.gizmos.release()
		map.handles.release()
		map.boxes.release()
		_reset()
		map.queue_redraw()
	elif sc.matches("edit.deselect", e) and sel.size() > 0:
		sel.set_single("")
	else:
		return false
	return true


## SN: arrow keys nudge, R / Shift+R turn 90 degrees, G toggles the grid. True = the key was one of these.
func _transform_key(map: MapView, e: InputEventKey) -> bool:
	var sc := map.shortcuts
	if _intent != Intent.NONE:
		return false
	for act: String in ["up", "down", "left", "right"]:
		for big in [false, true]:
			if sc.matches("edit.nudge_%s%s" % [act, "_big" if big else ""], e):
				SelectionOps.nudge(map.doc, map.selection, Snapping.nudge_delta(e.keycode, big, map.snap.step if map.snap.on else 1.0))
				map.queue_redraw()
				return true
	if sc.matches("edit.turn_left", e):
		SelectionOps.turn(map.doc, map.selection, 90.0)
	elif sc.matches("edit.turn_right", e):
		SelectionOps.turn(map.doc, map.selection, -90.0)
	elif sc.matches("edit.snap_toggle", e):
		map.snap.set_grid(not map.snap.on)
	else:
		return false
	map.queue_redraw()
	return true


## Alt+drag: the dragged thing is copied in place and the drag carries the copy (inside the drag's interaction: one undo step).
func _drag_copy(map: MapView) -> void:
	var made := SelectionOps.paste_copy_here(map.doc, map.selection)
	if made.is_empty():
		return
	if _intent == Intent.ENTITY:
		_entity = map.selection.primary
		_entity_origin = map.doc.world_pos(_entity)
	else:
		_start_group(map)


# --- selection by rectangle -------------------------------------------------------------------------

## Positioned entities (layers excluded) whose marker is inside a screen rectangle; curves count when any of their points is.
static func ids_in_rect(map: MapView, r: Rect2) -> Array:
	var out: Array = []
	for id_: String in map.doc.entities:
		if map.doc.get_entity(id_).kind == "layer" or not map.doc.has_pos(id_):
			continue
		if Curves.is_curve(map.doc, id_):
			for w in Curves.world_points(map.doc, id_):
				if r.has_point(map.world_to_screen(w)):
					out.append(id_)
					break
		elif r.has_point(map.world_to_screen(map.doc.world_pos(id_))):
			out.append(id_)
	return out


static func select_in_rect(map: MapView, r: Rect2, additive: bool = false) -> void:
	SelectionOps.select_ids(map.doc, map.selection, ids_in_rect(map, r), additive)


# --- overlay ---------------------------------------------------------------------------------------

func draw(map: MapView) -> void:
	if _intent == Intent.BOX and _dragging:
		var r := Rect2(_press, _box_to - _press).abs()
		map.draw_rect(r, Color(0.4, 0.8, 1.0, 0.12))
		map.draw_rect(r, Color(0.4, 0.8, 1.0, 0.8), false, 1.0)


# --- the declaration (UI-3; its Transform set arrives with the viewport header's Snap, UI-6) ---------------

func title() -> String:
	return "Select"


func icon() -> String:
	return "tool_select"


func help() -> String:
	return "Click to select, drag to move; double-click opens the properties."


func keywords() -> Array:
	return ["move", "rotate", "pick"]


func key_hints(_mods: Dictionary) -> Array:
	var hints: Array = [["Click", "select"], ["Ctrl+click", "add"], ["Drag", "move"], ["Alt+drag", "copy"], ["Drag a box's edge", "resize (Alt: both sides)"], ["Double-click", "properties"],
		["R", "turn 90°"], ["G", "snap"], ["Alt while dragging a border point", "no snap, this border alone"], ["Right drag", "pan"]]
	var sel_id: String = selection.primary if selection != null else ""
	if sel_id != "" and _map_ref != null and _map_ref.doc.has_entity(sel_id) and Curves.is_curve(_map_ref.doc, sel_id):  # P3a: the point gestures of a selected line
		hints.insert(hints.size() - 1, ["Shift+click line / end / point", "insert / add / remove a point"])
		hints.insert(hints.size() - 1, ["+ on the line", "insert a point"])
		hints.insert(hints.size() - 1, ["Delete on a point", "remove it"])
		hints.insert(hints.size() - 1, ["Double-click a joined point or its line", "unjoin"])
	return hints


## The selection lives in the Selection service (ctx.selection): set by the ToolManager's map when known.
var selection: Selection
var _map_ref: MapView  ## UF-7: the map of the last press (status() has none)


func activate(map: MapView) -> void:
	selection = map.selection
	_map_ref = map


var transform_sets: Array = []  ## UI-6: the Transform set (grid snap and its step; the viewport header's Snap shows the same values)


func property_sets() -> Array:
	return transform_sets


func status() -> String:
	var n: int = selection.size() if selection != null else 0
	if _map_ref != null and _map_ref.handles.shared_note() != "":
		return _map_ref.handles.shared_note()
	return "%d selected" % n if n > 0 else ""
