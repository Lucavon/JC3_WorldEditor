class_name DrawCurveTool
extends PlacementTool
## Draws a curve or border point by point (road, rail, sea lane, river, patrol path, air spline, region, province ...): left clicks add
## points, double click or Enter finishes, Backspace drops the last point, Esc cancels; a click on the first point closes a road /
## sea lane loop (rail, region, province are always loops). `polygon`: the outline of an audio / detail / wave area (shape "polygon", the
## same keys; a click on the first point or Enter closes it; at least 3 corners; shapes that cross themselves are refused). The end points of a road / sea lane snap to another road's / lane's
## control point within SNAP_PX (a junction). Finishing adds one entity (one undo step), selects it and opens its property window.

const SNAP_PX := Junctions.SNAP_PX

var points: Array = []  ## world X/Z clicked so far
var polygon := false  ## a zone kind drawn as an outline (Placement.has_polygon_mode) instead of a circle: always a closed loop
var force_free := false  ## tests: as Alt held (no border snapping)
var _hover_hit := {}  ## UF-7: the neighbouring border under the cursor ({} = none)
var _last_hit := {}  ## UF-7: the neighbouring border the last point landed on: the next one on it follows it (trace)


func _init() -> void:
	id = "draw_curve"


## A loop kind closes back on its first point (rail, region, province, a zone outline); a road / sea lane only when the user clicks it.
func _is_loop() -> bool:
	return polygon or kind in Placement.ALWAYS_CLOSED


func hint() -> String:
	return "Drawing %s (%d points%s): click = add point, double click / Enter = finish, Backspace = undo point, Esc = cancel%s" % [
		label, points.size(), ", loop" if _is_loop() else "",
		", click the first point = close it" if _is_loop() or kind in Placement.CLOSABLE else ""]


## UF-7: is this a border that can share a line with a neighbour, right now?
func _snaps_borders(map: MapView) -> bool:
	return Curves.POLYGON_KINDS.has(kind) and map.snap.borders and not force_free and not Input.is_key_pressed(KEY_ALT)


func _border_hit(map: MapView, w: Vector2) -> Dictionary:
	return BorderSnap.find(doc, w, SNAP_PX / maxf(map.scale_px, 0.0001)) if _snaps_borders(map) else {}


## The neighbour's points between the last point and a hit on the same border.
func _traced(map: MapView, hit: Dictionary, long_way: bool) -> PackedVector2Array:
	if hit.is_empty() or _last_hit.is_empty() or not _snaps_borders(map):
		return PackedVector2Array()
	var pair := BorderSnap.on_one_loop(doc, _last_hit, hit)
	return BorderSnap.trace(BorderOverlap.of(doc).loops[pair[0]["id"]], pair[0], pair[1], long_way) if not pair.is_empty() else PackedVector2Array()


func deactivate(map: MapView) -> void:
	points.clear()
	_last_hit = {}
	_hover_hit = {}
	super.deactivate(map)


func input(map: MapView, event: InputEvent) -> bool:
	if event is InputEventMouseMotion:
		cursor = map.screen_to_world(event.position)
		_hover_hit = _border_hit(map, cursor)
		if not _hover_hit.is_empty():
			cursor = _hover_hit["w"]
		has_cursor = true
		if not points.is_empty():
			status_changed.emit()  # the length so far is in the status line
		map.queue_redraw()
		return false
	if event is InputEventMouseButton and event.button_index == MOUSE_BUTTON_LEFT:
		if not event.pressed:
			return true
		map.grab_focus()
		var w := map.screen_to_world(event.position)
		if event.double_click:
			finish(map)
			return true
		if points.size() >= (3 if _is_loop() else 2) and (_is_loop() or kind in Placement.CLOSABLE) and map.world_to_screen(points[0]).distance_to(event.position) <= SNAP_PX:
			finish(map, true)
			return true
		var hit := _border_hit(map, w)
		if not hit.is_empty():
			w = hit["w"]
			points.append_array(_traced(map, hit, event.shift_pressed))
		_last_hit = hit
		points.append(w)
		map.queue_redraw()
		return true
	if event is InputEventKey and event.pressed:
		var sc := map.shortcuts
		if sc.matches("place.cancel", event):
			end()
			return true
		if sc.matches("place.finish", event) or event.keycode == KEY_KP_ENTER:
			finish(map)
			return true
		if sc.matches("place.back", event) and not points.is_empty():
			points.pop_back()
			_last_hit = {}
			map.queue_redraw()
			return true
	return false


## Adds the curve (closed = the user closed it on its first point). Stays active when too few points.
func finish(map: MapView, closed: bool = false) -> String:
	var is_closed := polygon or Placement.closed_for(kind, closed)
	var need := Placement.min_points(kind, is_closed)
	var at: Vector2 = points[points.size() - 1] if not points.is_empty() else map.cursor_world
	if points.size() < need:  # not a state: drawing goes on (R3 callout at the point)
		MapCallout.refuse(map, at, "%s needs at least %d points (has %d): keep clicking" % [label, need, points.size()])
		return ""
	# R3-f: an outline that crosses itself is placed and marked (the schema rule <kind>.points.no_self_cross, callout below)
	var mid := Vector2.ZERO
	for p: Vector2 in points:
		mid += p
	var parent := Placement.parent_for(doc, kind, mid / maxf(points.size(), 1), map.selection.primary)
	if parent == "":
		MapCallout.refuse(map, at, "Cannot add %s: %s" % [label, Placement.why(kind)])
		return ""
	var pts: Array = points.duplicate()
	var junctions := [] if is_closed else _junctions(map, pts, doc.layer_of(parent))
	var hs: Array = []
	for p: Vector2 in pts:
		hs.append(ground(p))
	var props := Placement.curve_props(doc, kind, parent, pts, hs, closed, preset)
	if not junctions.is_empty():
		props["junctions"] = junctions
	doc.begin_interaction("Add %s" % label)  # UF-7: the new border and what it shares with its neighbours are one undo step
	var id_ := doc.add_entity(kind, parent, props)
	if Curves.POLYGON_KINDS.has(kind) and _snaps_borders(map):
		for c: Command in BorderSnap.weld_cmds(doc, id_):
			doc.execute(c)
	doc.end_interaction()
	points.clear()
	_last_hit = {}
	map.selection.set_single(id_)
	added.emit(id_)
	message.emit("Added %s %s with %d points%s" % [kind, props["name"], (props["points"] as Array).size(),
		"" if junctions.is_empty() else ", %d junction(s)" % junctions.size()])
	end()  # (the new curve is selected: the docked Inspector shows it; no floating window pops up)
	MapCallout.after_place(map, at, id_)  # R3: placed but marked (a province without a region): the problem and its fixes, here
	return id_


## Road / sea lane ends on another curve's control point (within SNAP_PX): the end snaps onto it and becomes a junction.
func _junctions(map: MapView, pts: Array, layer: String) -> Array:
	var key: String = {"road": "road", "sea_lane": "lane"}.get(kind, "")
	if key == "":
		return []
	var out: Array = []
	for end_: String in ["start", "end"]:
		var i := 0 if end_ == "start" else pts.size() - 1
		var hit := Junctions.candidate_in(doc, kind, layer, "", pts[i], map.world_to_screen, SNAP_PX)
		if not hit.is_empty():
			pts[i] = hit["w"]
			out.append({"at": end_, "to": {key: hit["name"], "point": hit["point"]}})
	return out


func draw(map: MapView) -> void:
	var col := Color("ffd060")
	var line := PackedVector2Array()
	for p: Vector2 in points:
		line.append(map.world_to_screen(p))
	if has_cursor:
		for q: Vector2 in _traced(map, _hover_hit, Input.is_key_pressed(KEY_SHIFT)):
			line.append(map.world_to_screen(q))
		line.append(map.world_to_screen(cursor))
	if _is_loop() and line.size() >= 3:
		line.append(line[0])
	if line.size() >= 2:
		map.draw_polyline(line, col, 2.0)
	for i in points.size():
		var sp := map.world_to_screen(points[i])
		map.draw_rect(Rect2(sp - Vector2(4, 4), Vector2(8, 8)), Color.WHITE if i == 0 else col)
	if not _hover_hit.is_empty():  # UF-7: this point would land on the neighbour
		map.draw_arc(map.world_to_screen(_hover_hit["w"]), 11.0, 0.0, TAU, 28, Color("ffd060"), 2.5)
	if Junctions.KEYS.has(kind) and has_cursor:  # the ring shows where an end would join another line (the end snaps onto it when the line is finished)
		var layer := doc.layer_of(Placement.parent_for(doc, kind, cursor, map.selection.primary))
		var hit := Junctions.candidate_in(doc, kind, layer, "", cursor, map.world_to_screen, SNAP_PX)
		if not hit.is_empty():
			map.draw_arc(map.world_to_screen(hit["w"]), 11.0, 0.0, TAU, 28, Color("ffd060"), 2.5)


# --- the declaration (UI-3; its Curve set arrives with the Assets panel, UI-6) ---------------------------------

func title() -> String:
	return "Draw"


func icon() -> String:
	return "tool_draw"


func help() -> String:
	if kind == "province":  # R3.6: where a province goes
		return "A province belongs to a region. Click to add points; near a neighbour they land on its border."
	return "Click to add points; double-click or Enter finishes."


func key_hints(_mods: Dictionary) -> Array:
	if Curves.POLYGON_KINDS.has(kind):
		return [["Click", "add point"], ["Click a neighbour twice", "follow its border"], ["Shift+click", "the long way round"], ["Alt", "no snapping"],
			["Enter / double-click", "finish"], ["Backspace", "remove last point"], ["Esc", "cancel"]]
	return [["Click", "add point"], ["Enter / double-click", "finish"], ["Backspace", "remove last point"], ["Esc", "cancel"]]


func status() -> String:
	var length := " · %.0f m" % Placement.length_of(points + ([cursor] if has_cursor else []), false) if points.size() >= 1 and has_cursor else ""
	var region := ""
	if kind == "province" and doc != null:  # R3.6: the region it will join, or that it will need one
		var c: Vector2 = cursor if points.is_empty() else points[0]
		var r := Placement.parent_for(doc, "province", c, "")
		region = " · Region: %s" % doc.display_name(r) if doc.has_entity(r) and doc.get_entity(r).kind == "region" else " · no region in this layer: the province will need one"
	return "Drawing %s · %d point%s%s%s%s" % [label, points.size(), "" if points.size() == 1 else "s", length, " · loop" if _is_loop() else "", region]


func pending() -> bool:
	return not points.is_empty()
