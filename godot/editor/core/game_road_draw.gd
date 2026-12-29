class_name GameRoadDraw
extends RefCounted
## Drawing a new road in the running game (the in-game placer's "Roads", mod/src/features/place_tool.cpp): every click is a point where the cursor meets
## the ground, a sculpted rock's top too (PointEdits.pin keeps the road on that level). The first click starts the line, the second makes the road entity,
## each further one adds a point at its end: every click from the second on is one undo step. A click on another road's point joins it, one on the
## line's own first point closes the loop, one on the last point or Esc / right click in the game ends the line.
## The document is the only state: the line the game draws (`place line`) is sent again whenever it changes, by a click, an undo or an edit on the map.
## The road itself (bed and surface) appears with the second click and grows with each further one (LiveRoads); its junctions and its traffic come with the settle.

const SAME_POINT_M := 1.0  ## a click this close to the last point ends the line (a double click)
const LINE_POINTS := 40  ## the game's line shows the last points only (one link line)

var ctx: EditorContext
var send := Callable()  ## (line: String): to the game
var refuse := Callable()  ## (text: String): said in the editor and in the game
var preset := ""  ## "" = not drawing
var road := ""  ## the entity, "" until the second click

var _first = null  # Vector3: the first click, kept for an undo of the second one
var _bus: EventBus


func active() -> bool:
	return preset != ""


func start(p_preset: String) -> void:
	stop()
	preset = p_preset
	if ctx.doc != null and _bus != ctx.doc.bus:
		_bus = ctx.doc.bus
		_bus.entity_changed.connect(_on_doc.unbind(1))
		_bus.entity_added.connect(_on_doc)
		_bus.entity_removed.connect(_on_doc)
	_send_line()


## The game stopped placing: the line is finished.
func stop() -> void:
	if not active():
		return
	preset = ""
	if _has_road():
		send.call("place notice Road drawn. Traffic and junctions follow when you pause")
	elif _first != null:
		refuse.call("A road needs at least 2 points: nothing was drawn")
	road = ""
	_first = null
	send.call("place line")


func click(hit: Vector3) -> void:
	var doc := ctx.doc
	if not active() or doc == null:
		return
	if doc.frozen or doc.in_interaction():
		refuse.call("Busy: the editor is in the middle of an edit")
		return
	var w := Vector2(hit.x, hit.z)
	if _first == null:
		if Placement.parent_for(doc, "road", w, _selected()) == "":
			refuse.call("Cannot draw a road here: %s" % Placement.why("road"))
			return
		_first = hit
	elif not _has_road():
		if Vector2(_first.x, _first.z).distance_to(w) <= SAME_POINT_M:
			return  # (a double click on the first point: still one point)
		_make(hit)
	else:
		var pts := Curves.world_points(doc, road)
		if pts[pts.size() - 1].distance_to(w) <= SAME_POINT_M or Curves.is_closed(doc, road):
			send.call("place end")  # (its answer, the `state` event, ends the line here)
			return
		if pts.size() >= 3 and pts[0].distance_to(w) <= LiveRoads.GAME_SNAP_M:
			_close()
			return
		_add(hit)
	_send_line()


## Backspace in the game: the last point goes (one undo step); with two points left the road goes and its first point stays.
func back() -> void:
	if not active() or ctx.doc == null or ctx.doc.frozen or ctx.doc.in_interaction():
		return
	if not _has_road():
		_first = null
	else:
		var n := (ctx.doc.get_entity(road).props["points"] as Array).size()
		if n > 2:
			ctx.doc.begin_interaction("Remove point")
			PointEdits.remove(ctx.doc, road, n - 1)
			ctx.doc.end_interaction()
		else:
			ctx.doc.remove_entity(road)
	_send_line()


## The points so far, world metres.
func line() -> Array:
	if not _has_road():
		return [_first] if _first != null else []
	var out: Array = []
	var xf: Array = ctx.doc.world_xf3(road)
	var flat := Curves.world_points(ctx.doc, road)
	var pts: Array = ctx.doc.get_entity(road).props["points"]
	for i in flat.size():
		out.append(Vector3(flat[i].x, (xf[0] as Vector3).y + (pts[i].y if pts[i] is Vector3 else float(pts[i][1])), flat[i].y))
	return out


func _has_road() -> bool:
	return road != "" and ctx.doc != null and ctx.doc.has_entity(road)


func _selected() -> String:
	return ctx.selection.primary if ctx.selection != null else ""


func _on_doc(id: String) -> void:
	if active() and id == road:
		_send_line()


func _send_line() -> void:
	var parts := PackedStringArray(["place line"])
	for p: Vector3 in line().slice(-LINE_POINTS):
		parts.append("%.2f %.2f %.2f" % [p.x, p.y, p.z])
	send.call(" ".join(parts))


## Another road's point within reach of a click ({} = none), as a map drag finds it.
func _join(layer: String, exclude: String, w: Vector2) -> Dictionary:
	return Junctions.candidate_in(ctx.doc, "road", layer, exclude, w, func(v: Vector2) -> Vector2: return v, LiveRoads.GAME_SNAP_M)


func _make(hit: Vector3) -> void:
	var doc := ctx.doc
	var clicks: Array = [_first, hit]
	var parent := Placement.parent_for(doc, "road", Vector2(_first.x + hit.x, _first.z + hit.z) * 0.5, _selected())
	if parent == "":
		refuse.call("Cannot draw a road here: %s" % Placement.why("road"))
		return
	var layer := doc.layer_of(parent)
	var pts: Array = []
	var heights: Array = []
	var joins: Array = []
	for i in 2:
		var w := Vector2(clicks[i].x, clicks[i].z)
		var j := _join(layer, "", w)
		if not j.is_empty():
			joins.append({"at": "start" if i == 0 else "end", "to": {Junctions.KEYS["road"]: j["name"], "point": j["point"]}})
			w = j["w"]
		pts.append(w)
		heights.append(clicks[i].y - HeightField.SEA)
	var props := Placement.curve_props(doc, "road", parent, pts, heights, false, {"preset": preset})
	if not joins.is_empty():
		props["junctions"] = joins
	doc.begin_interaction("Draw road")
	road = doc.add_entity("road", parent, props)
	for i in 2:
		PointEdits.pin(doc, road, i, clicks[i].y)
	doc.end_interaction()
	if ctx.selection != null:
		ctx.selection.set_single(road)


func _add(hit: Vector3) -> void:
	var doc := ctx.doc
	var w := Vector2(hit.x, hit.z)
	var j := _join(doc.layer_of(road), road, w)
	doc.begin_interaction("Add road point")
	var i := PointEdits.extend(doc, road, false, w, j)
	PointEdits.move(doc, road, i, w if j.is_empty() else j["w"], hit.y)
	PointEdits.pin(doc, road, i, hit.y)
	_segments()
	doc.end_interaction()


## The line's first point was clicked again: a loop (its ends' joins go, they are no ends any more).
func _close() -> void:
	var doc := ctx.doc
	var n := (doc.get_entity(road).props["points"] as Array).size()
	doc.begin_interaction("Close road")
	PointEdits.write_join(doc, road, "start", {}, n)
	PointEdits.write_join(doc, road, "end", {}, n)
	doc.set_property(road, "closed", true)
	_segments()
	doc.end_interaction()
	send.call("place end")


## The road objects grow with the line, as for one drawn on the map.
func _segments() -> void:
	var n := Placement.segments_for(Array(Curves.world_points(ctx.doc, road)), Curves.is_closed(ctx.doc, road))
	if int(ctx.doc.get_entity(road).props.get("segments", 0)) != n:
		ctx.doc.set_property(road, "segments", n)
