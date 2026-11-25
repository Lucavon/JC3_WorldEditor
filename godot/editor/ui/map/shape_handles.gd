class_name ShapeHandles
extends RefCounted
## Point editing for every entity that has `points` (docs/editor-architecture.md §12.3): the border of a region / province and the curve kinds
## (road, rail, sea lane, river, patrol path, air spline; C1). Handles show on the primary selection; dragging one moves that point (one
## SetProperty on `points`, merged while the drag lasts = one undo step), Shift+click on an edge inserts a point, Shift+click on a point
## removes it (a border keeps MIN_LOOP_POINTS, a curve what Placement.min_points says). The END of an open road / sea lane snaps onto another
## line's control point within Junctions.SNAP_PX (a ring shows it) and becomes a junction in the same undo step; dragging it away drops the
## join. A "+" in the middle of each edge of a curve inserts a point there and grabs it; Delete with the cursor on a point removes it.
## Inserting / removing a point keeps the junction indexes right (Junctions.reindex). RL-5: Shift+click BEYOND an open end of a curve
## (a "+" ghost sits there) adds a point before the start / after the end (extend_end); a join on that end stays on its old point. The static
## helpers are shared with layers and tools.

const VERTEX_PICK_PX := 9.0
const CURVE_PICK_PX := 8.0
const MIN_LOOP_POINTS := PointEdits.MIN_LOOP_POINTS  ## a region / province keeps at least this many border points (core/point_edits.gd)
const END_REACH_PX := 90.0  ## RL-5: a Shift+click this close beyond an open end (not on a point or an edge) adds a point there
const GHOST_PX := 26.0  ## RL-5: the "+" ghost sits this far beyond each open end of the selected curve
const GHOST_HIT_PX := 14.0  ## RL-5 fixes: a plain press this close to a "+" ghost extends there (as in the game) and grabs the new end
const MID_CLEAR_PX := 28.0  ## a "+" sits in the middle of an edge of the selected curve when the edge has this much room on each side of it
const MID_HIT_PX := 9.0  ## a plain press this close to that "+" inserts a point there (as in the game) and grabs it

var map: MapView
var drag_index := -1  ## the point being dragged (-1 = none)
var snap_ring := Vector2.INF  ## world X/Z of the junction ring while a dragged end can join (INF = none)
var force_free := false  ## tests: as Alt held (no snapping, this border's point alone)
var shared: Array = []  ## UF-7: the neighbours' points that move with the grabbed one: [[id, index]]
var _overlaps_before: Array = []
var _overlap_callout := PackedVector2Array()
var _overlap_entity := ""
var _drag_id := ""


func _init(p_map: MapView) -> void:
	map = p_map
	if map.doc != null:
		map.doc.bus.entity_changed.connect(_zone_shape_changed)


## An audio / detail / water area switched to the shape "polygon" without corners: it starts from its circle / box outline (own undo step).
func _zone_shape_changed(id: String, props: Array) -> void:
	if not props.has("shape") or not map.doc.has_entity(id) or not Curves.ZONE_KINDS.has(map.doc.get_entity(id).kind):
		return
	var e: Entity = map.doc.get_entity(id)
	var pts = e.props.get("points")
	if str(e.props.get("shape", "")) == "polygon" and not (pts is Array and pts.size() >= 3):
		map.doc.set_property(id, "points", Curves.outline_points(map.doc, id), false)


# --- geometry (the shared helpers are in core/curves.gd) -----------------------------------------

## The curve point nearest to a screen position (Curves.nearest_on_line with this map's projection).
static func nearest_on_line(map: MapView, id: String, screen: Vector2) -> Dictionary:
	return Curves.nearest_on_line(map.doc, id, screen, map.world_to_screen, map.screen_to_world)


## Local point value for a world X/Z in the entity's frame, in the same representation as the entity's current points (y kept).
static func local_point(doc: Document, id: String, w: Vector2, like):
	return PointEdits.local_point(doc, id, w, like)


# --- queries and edits (instance: they use the map's projection) --------------------------------

## Can the points of this entity be edited with handles? A border polygon or a curve.
static func editable(doc: Document, id: String) -> bool:
	return Curves.is_polygon(doc, id) or Curves.is_curve(doc, id)


## At least this many points stay (a border: MIN_LOOP_POINTS; a curve: what drawing it needs).
static func min_points(doc: Document, id: String) -> int:
	return PointEdits.min_points(doc, id)


## Index (0-based) of the point within VERTEX_PICK_PX of a screen point, else -1.
func vertex_at(id: String, screen: Vector2) -> int:
	var best := -1
	var best_d := VERTEX_PICK_PX
	var pts := Curves.world_points(map.doc, id)
	for i in pts.size():
		var d := map.world_to_screen(pts[i]).distance_to(screen)
		if d <= best_d:
			best_d = d
			best = i
	return best


## Index i of the edge (i -> i+1, closing edge included for a loop) within VERTEX_PICK_PX of a screen point, else -1.
func edge_at(id: String, screen: Vector2) -> int:
	var pts := Curves.world_points(map.doc, id)
	var n := pts.size() if Curves.is_closed(map.doc, id) else pts.size() - 1
	for i in n:
		var a := map.world_to_screen(pts[i])
		var b := map.world_to_screen(pts[(i + 1) % pts.size()])
		if Geometry2D.get_closest_point_to_segment(screen, a, b).distance_to(screen) <= VERTEX_PICK_PX:
			return i
	return -1


## The first / last point of an open road or sea lane: the only ones that can join another line.
func is_joinable_end(id: String, i: int, n: int) -> bool:
	return Junctions.supports(map.doc, id) and not Curves.is_closed(map.doc, id) and (i == 0 or i == n - 1)


## Moves point i to a world X/Z: one SetProperty on `points`, merged while the drag lasts (one undo step). The end of an open road / sea lane
## that comes within snapping distance of another line's control point lands on it and the join is written to `junctions` in the same step;
## moved away again, the join is dropped.
func move_vertex(id: String, i: int, w: Vector2) -> void:
	var pts: Array = map.doc.get_entity(id).props["points"].duplicate()
	if i < 0 or i >= pts.size():
		return
	var end_ := is_joinable_end(id, i, pts.size())
	var join := {}
	snap_ring = Vector2.INF
	if _is_border(id):
		_move_border_point(id, i, w, pts)
		return
	if end_:
		join = Junctions.candidate(map.doc, id, w, map.world_to_screen)
		if not join.is_empty():
			w = join["w"]
			snap_ring = w
	PointEdits.move(map.doc, id, i, w)
	if end_:
		PointEdits.write_join(map.doc, id, "start" if i == 0 else "end", join, pts.size())


## UF-7: a border point lands on a neighbour within snapping distance (ring), and the neighbours' points that were on it come along.
func _move_border_point(id: String, i: int, w: Vector2, pts: Array) -> void:
	var free := _free()
	var hit := {}
	if not free and map.snap.borders:
		var exclude: Array = [id]
		exclude.append_array(shared.map(func(s: Array) -> String: return s[0]))
		hit = BorderSnap.find(map.doc, w, Junctions.SNAP_PX / maxf(map.scale_px, 0.0001), exclude)
	if not hit.is_empty():
		w = hit["w"]
		snap_ring = w
	pts[i] = BorderSnap.local_exact(map.doc, id, w, pts[i]) if not hit.is_empty() or not (shared.is_empty() or free) else local_point(map.doc, id, w, pts[i])
	map.doc.set_property(id, "points", pts)
	if free:
		return
	for s: Array in shared:
		var other: Array = map.doc.get_entity(s[0]).props["points"].duplicate()
		other[s[1]] = BorderSnap.local_exact(map.doc, s[0], w, other[s[1]])
		map.doc.set_property(s[0], "points", other)


## UF-7 at the end of a border point's drag, still inside its undo step (the SelectTool calls it before it closes the step): what it landed on really shares it.
func finish_drag() -> void:
	if drag_index < 0 or not map.doc.has_entity(_drag_id) or not _is_border(_drag_id):
		return
	if snap_ring != Vector2.INF:
		for c: Command in BorderSnap.weld_cmds(map.doc, _drag_id, [drag_index]):
			map.doc.execute(c)
	var new_hits := BorderOverlap.of(map.doc).hits(_drag_id).filter(func(h: Dictionary) -> bool: return not _overlaps_before.has(h["other"]))
	_overlap_callout = (new_hits[0]["pieces"] as Array)[0] if not new_hits.is_empty() else PackedVector2Array()
	_overlap_entity = _drag_id


## UF-6: the drag left a new overlap: said at the place (guidelines §4), with its fix.
func _say_overlap() -> void:
	var c := MapCallout.of(map)
	if _overlap_callout.is_empty() or c == null or c.ctx.validator == null:
		_overlap_callout = PackedVector2Array()
		return
	c.ctx.validator.flush()
	var list: Array = c.ctx.validator.problems_of(_overlap_entity).filter(func(p: Dictionary) -> bool: return str(p["rule"]).ends_with(".overlap"))
	if not list.is_empty():
		c.show_at(BorderOverlap.centre_of(_overlap_callout), "Borders overlap here", list)
	_overlap_callout = PackedVector2Array()


func insert_vertex(id: String, at: int, w: Vector2) -> void:
	map.doc.begin_interaction("Insert point")
	PointEdits.insert(map.doc, id, at, w)
	if _is_border(id) and not _free():  # UF-7: on a shared edge the neighbour gets the point too
		for c: Command in BorderSnap.weld_cmds(map.doc, id, [at]):
			map.doc.execute(c)
	map.doc.end_interaction()


func remove_vertex(id: String, i: int) -> void:
	var pts: Array = map.doc.get_entity(id).props["points"].duplicate()
	if pts.size() <= min_points(map.doc, id):
		return
	var with_it: Array = BorderSnap.coincident(map.doc, id, Curves.world_points(map.doc, id)[i]) if _is_border(id) and not _free() else []
	map.doc.begin_interaction("Remove point")
	PointEdits.remove(map.doc, id, i)
	for s: Array in with_it:  # UF-7: a shared point goes from both borders
		var other: Array = map.doc.get_entity(s[0]).props["points"].duplicate()
		if other.size() > min_points(map.doc, s[0]):
			other.remove_at(s[1])
			map.doc.set_property(s[0], "points", other, false)
	map.doc.end_interaction()


## Delete with the cursor on a point of the selected line or border: that point goes (Shift+click's edit), not the entity. True = the key is used up,
## also when the line must keep its last points (remove_vertex does nothing then).
func delete_hovered(screen: Vector2) -> bool:
	var id := map.selection.primary
	if id == "" or not editable(map.doc, id) or not Rect2(Vector2.ZERO, map.size).has_point(screen):
		return false
	var v := vertex_at(id, screen)
	if v < 0:
		return false
	remove_vertex(id, v)
	return true


## A double click on a joined point of the selected line, or on the line next to one: the join at that point goes (the points stay). True = it did.
func unjoin_at(screen: Vector2) -> bool:
	var id := map.selection.primary
	if id == "" or not Curves.is_curve(map.doc, id):
		return false
	var k := _joined_point_at(id, screen)
	if k < 0:
		return false
	map.doc.begin_interaction("Remove join")
	PointEdits.unjoin(map.doc, id, k)
	map.doc.end_interaction()
	return true


## The joined point a click at `screen` means: the point itself, else the joined end of the edge there (the nearer one if both are), -1 = none.
func _joined_point_at(id: String, screen: Vector2) -> int:
	var joined := Junctions.joined_points(map.doc, id)
	var v := vertex_at(id, screen)
	if v >= 0:
		return v if joined.has(v) else -1
	var e := edge_at(id, screen)
	if e < 0:
		return -1
	var pts := Curves.world_points(map.doc, id)
	var b := (e + 1) % pts.size()
	if joined.has(e) and joined.has(b):
		return e if map.world_to_screen(pts[e]).distance_to(screen) <= map.world_to_screen(pts[b]).distance_to(screen) else b
	return e if joined.has(e) else (b if joined.has(b) else -1)


## RL-5: the open end of curve `id` that a click at `screen` is BEYOND: {"end": "start" | "end"} (the nearer one if both), {} = none. Beyond =
## on the far side of the end along the line's own direction there (from its neighbour point to the end), within END_REACH_PX.
func extension_at(id: String, screen: Vector2) -> Dictionary:
	if not Curves.is_curve(map.doc, id) or Curves.is_closed(map.doc, id):
		return {}
	var pts := Curves.world_points(map.doc, id)
	if pts.size() < 2:
		return {}
	var best := {}
	var best_d := END_REACH_PX
	for at_start: bool in [true, false]:
		var a := map.world_to_screen(pts[0 if at_start else pts.size() - 1])
		var out := a - map.world_to_screen(pts[1 if at_start else pts.size() - 2])
		if out.length() < 1.0:
			continue
		var v := screen - a
		if v.dot(out.normalized()) > 0.0 and v.length() <= best_d:
			best_d = v.length()
			best = {"end": "start" if at_start else "end"}
	return best


## RL-5: nothing but the curve itself (or a layer's own area) is under a screen position: a Shift+click there is for us, not a multi-select.
func _free_for_extension(id: String, screen: Vector2) -> bool:
	var hit := str(map.pick_hit(screen)["id"])
	return hit in ["", id] or (map.doc.has_entity(hit) and map.doc.get_entity(hit).kind == "layer")


## RL-5: a road / sea lane end placed at `screen` would join another line's point (the click is on it): that is what the click means.
func _joins_at(id: String, screen: Vector2) -> bool:
	return Junctions.supports(map.doc, id) and not Junctions.candidate(map.doc, id, map.screen_to_world(screen), map.world_to_screen).is_empty()


## RL-5: the "+" ghost of an open end (screen position, GHOST_PX beyond the end along the line); INF = this curve has no such end.
func ghost_at(id: String, at_start: bool) -> Vector2:
	if not Curves.is_curve(map.doc, id) or Curves.is_closed(map.doc, id):
		return Vector2.INF
	var pts := Curves.world_points(map.doc, id)
	if pts.size() < 2:
		return Vector2.INF
	var a := map.world_to_screen(pts[0 if at_start else pts.size() - 1])
	var out := a - map.world_to_screen(pts[1 if at_start else pts.size() - 2])
	return a + out.normalized() * GHOST_PX if out.length() >= 1.0 else Vector2.INF


## RL-5 fixes: the "+" ghost of an open end of curve `id` that a press at `screen` is on: {"end": "start" | "end"}, {} = none.
func ghost_hit(id: String, screen: Vector2) -> Dictionary:
	for at_start: bool in [false, true]:
		var g := ghost_at(id, at_start)
		if g != Vector2.INF and g.distance_to(screen) <= GHOST_HIT_PX:
			return {"end": "start" if at_start else "end"}
	return {}


## The "+" between the points of curve `id`: [[edge index, screen position]], one per edge with room for it (MID_CLEAR_PX). Empty for a border.
func mid_ghosts(id: String) -> Array:
	var out: Array = []
	if not Curves.is_curve(map.doc, id):
		return out
	var pts := Curves.world_points(map.doc, id)
	for i in (pts.size() if Curves.is_closed(map.doc, id) else pts.size() - 1):
		var a := map.world_to_screen(pts[i])
		var b := map.world_to_screen(pts[(i + 1) % pts.size()])
		if a.distance_to(b) >= MID_CLEAR_PX * 2.0:
			out.append([i, (a + b) * 0.5])
	return out


## The "+" between two points of curve `id` that a press at `screen` is on: [edge index, screen position], [] = none.
func mid_hit(id: String, screen: Vector2) -> Array:
	var best: Array = []
	var best_d := MID_HIT_PX
	for g: Array in mid_ghosts(id):
		var d := (g[1] as Vector2).distance_to(screen)
		if d <= best_d:
			best_d = d
			best = g
	return best


## RL-5: adds a point before the start (`at_start`) or after the end of an open curve, at world X/Z `w` (the height of the end it grows from; a
## follow road takes the ground's anyway). A road / sea lane end that lands within snapping distance of another line's point lands on it and
## joins it (like dragging an end). The join that sat on that end stays on its old point (Junctions.reindex), all in one undo step.
## Returns the index of the new point (-1 = nothing added).
func extend_end(id: String, at_start: bool, w: Vector2) -> int:
	var pts: Array = map.doc.get_entity(id).props["points"].duplicate()
	if pts.size() < 2 or Curves.is_closed(map.doc, id):
		return -1
	var join := {}
	if Junctions.supports(map.doc, id):
		join = Junctions.candidate(map.doc, id, w, map.world_to_screen)
		if not join.is_empty():
			w = join["w"]
	map.doc.begin_interaction("Add point at the %s of %s" % ["start" if at_start else "end", map.doc.display_name(id)])
	var at := PointEdits.extend(map.doc, id, at_start, w, join)
	map.doc.end_interaction()
	return at


# --- mouse -----------------------------------------------------------------------------------------

## A left press on the primary selection's points. "" = not for us; "edit" = a point was inserted / removed (done); "drag" = a point
## was grabbed (the SelectTool starts moving it once the press has moved far enough).
func press(event: InputEventMouseButton) -> String:
	var id := map.selection.primary
	if id == "" or not editable(map.doc, id) or event.double_click:
		return ""
	var v := vertex_at(id, event.position)
	if event.shift_pressed:
		if v >= 0:
			remove_vertex(id, v)
			return "edit"
		var e := edge_at(id, event.position)
		if e >= 0:
			insert_vertex(id, e + 1, map.screen_to_world(event.position))
			return "edit"
		var x := extension_at(id, event.position)  # RL-5: beyond an open end, unless something else is under the click (Shift+click adds it to the selection)
		if not x.is_empty() and (_free_for_extension(id, event.position) or _joins_at(id, event.position)):
			extend_end(id, x["end"] == "start", map.screen_to_world(event.position))
			return "edit"
		return ""
	if v >= 0:
		drag_index = v
		_drag_id = id
		_grab_shared(id, v)
		return "drag"
	var gh := ghost_hit(id, event.position)  # RL-5 fixes: a plain press on the "+" extends (as in the game) and takes the new end: a drag goes on from there
	if not gh.is_empty():
		var at := extend_end(id, gh["end"] == "start", map.screen_to_world(ghost_at(id, gh["end"] == "start")))
		if at >= 0:
			drag_index = at
			_drag_id = id
			_grab_shared(id, at)
			return "drag"
		return "edit"
	var mid := mid_hit(id, event.position)  # a plain press on the "+" between two points inserts there (as in the game) and grabs the new point
	if not mid.is_empty():
		insert_vertex(id, int(mid[0]) + 1, map.screen_to_world(mid[1]))
		drag_index = int(mid[0]) + 1
		_drag_id = id
		_grab_shared(id, drag_index)
		return "drag"
	return ""


## UF-7: is this one of the borders that can share a line, and is the Alt key not asking for this point alone?
func _is_border(id: String) -> bool:
	return Curves.POLYGON_KINDS.has(map.doc.get_entity(id).kind)


func _free() -> bool:
	return force_free or Input.is_key_pressed(KEY_ALT)


func _grab_shared(id: String, v: int) -> void:
	shared = []
	_overlaps_before = []
	if _is_border(id):
		shared = BorderSnap.coincident(map.doc, id, Curves.world_points(map.doc, id)[v])
		_overlaps_before = BorderOverlap.of(map.doc).hits(id).map(func(h: Dictionary) -> String: return h["other"])


## For the status bar: what the dragged point shares.
func shared_note() -> String:
	if drag_index < 0 or shared.is_empty():
		return ""
	if _free():
		return "this border's point alone"
	var names := PackedStringArray(shared.map(func(s: Array) -> String: return map.doc.display_name(s[0])))
	return "shared with %s, moving together (Alt = this one alone)" % ", ".join(names)


func motion(w: Vector2) -> void:
	if drag_index >= 0 and map.doc.has_entity(_drag_id):
		move_vertex(_drag_id, drag_index, w)


func release() -> void:
	_say_overlap()
	drag_index = -1
	_drag_id = ""
	snap_ring = Vector2.INF
	shared = []


## Squares on the primary selection's points (the ends of a line a bit bigger), the junction ring while a dragged end can join.
func draw(canvas: CanvasItem) -> void:
	var id := map.selection.primary
	if id == "" or not editable(map.doc, id):
		return
	var col: Color = Color(Curves.ZONE_COLOUR) if Curves.ZONE_KINDS.has(map.doc.get_entity(id).kind) else (map.polygon_layer.colour_of(map, id) if Curves.is_polygon(map.doc, id) else Color(EntityLayer.CURVE_COLOURS.get(map.doc.get_entity(id).kind, "b0b0b0")))
	var pts := Curves.world_points(map.doc, id)
	var curve := Curves.is_curve(map.doc, id)
	var rc := map.layer("road_check") as RoadCheckLayer
	for i in pts.size():
		var pt := map.world_to_screen(pts[i])
		var r := 5.0 if curve and (i == 0 or i == pts.size() - 1) else 4.0
		var fill := rc.node_colour(id, i, Color.WHITE) if rc != null and curve else Color.WHITE  # S2: red = an invalid stretch is attached
		canvas.draw_rect(Rect2(pt - Vector2(r, r), Vector2(r, r) * 2.0), fill)
		canvas.draw_rect(Rect2(pt - Vector2(r, r), Vector2(r, r) * 2.0), col.darkened(0.3), false, 1.0)
	if curve and not Curves.is_closed(map.doc, id):  # RL-5: "+" ghosts beyond the open ends (Shift+click there adds a point)
		for at_start: bool in [true, false]:
			var g := ghost_at(id, at_start)
			if g != Vector2.INF:
				_draw_plus(canvas, g, 7.0, Color(col.lightened(0.35), 0.85))
	if curve and drag_index < 0:  # the "+" between the points (a press inserts one there)
		var view := Rect2(Vector2.ZERO, map.size).grow(12.0)
		for m: Array in mid_ghosts(id):
			if view.has_point(m[1]):
				_draw_plus(canvas, m[1], 5.0, Color(col.lightened(0.35), 0.7))
	if snap_ring != Vector2.INF:
		canvas.draw_arc(map.world_to_screen(snap_ring), 11.0, 0.0, TAU, 28, Color("ffd060"), 2.5)


## A ring of radius r with a plus inside.
func _draw_plus(canvas: CanvasItem, at: Vector2, r: float, c: Color) -> void:
	canvas.draw_arc(at, r, 0.0, TAU, 20, c, 1.5)
	canvas.draw_line(at - Vector2(r * 0.5, 0), at + Vector2(r * 0.5, 0), c, 1.5)
	canvas.draw_line(at - Vector2(0, r * 0.5), at + Vector2(0, r * 0.5), c, 1.5)
