class_name BoxHandles
extends RefCounted
## Resize handles of the selected box on the map (BoxShape's kinds: water box, pad, box-shaped areas, occluders): drag an edge or a corner,
## the opposite one stays; Alt = both sides at once. The grid (Snap) rounds the sides to its step. The SelectTool owns the drag's undo step.

const EDGE_PX := 6.0
const CORNER_PX := 9.0
const MIN_PX := 14.0  ## a box smaller than this on the screen has no handles (they would cover it)
const COL := Color(1, 1, 1, 0.95)
const ACTIVE := Color("ffd060")

var map: MapView
var side := Vector2i.ZERO  ## the side being dragged (ZERO = none)
var _id := ""
var _start: Dictionary = {}
var _grab := Vector2.ZERO  ## from the press to the edge itself


func _init(p_map: MapView) -> void:
	map = p_map


## The box the handles belong to: the only selected entity, when it is one.
func box() -> String:
	var sel := map.selection
	if sel == null or sel.size() != 1 or not map.doc.has_entity(sel.primary):
		return ""
	var s := BoxShape.size_of(map.doc, sel.primary)
	return sel.primary if minf(s.x, s.y) > 0.0 and maxf(s.x, s.y) * map.scale_px >= MIN_PX else ""


func side_at(screen: Vector2) -> Vector2i:
	var id := box()
	if id == "":
		return Vector2i.ZERO
	var p := BoxShape.pose(map.doc, id)
	for x in [-1, 1]:
		for z in [-1, 1]:
			if _screen(p, Vector2(x, z)).distance_to(screen) <= CORNER_PX:
				return Vector2i(x, z)
	for s: Vector2i in [Vector2i(-1, 0), Vector2i(1, 0), Vector2i(0, -1), Vector2i(0, 1)]:
		var along := Vector2(s.y, s.x).abs()
		if Geometry2D.get_closest_point_to_segment(screen, _screen(p, Vector2(s) - along), _screen(p, Vector2(s) + along)).distance_to(screen) <= EDGE_PX:
			return s
	return Vector2i.ZERO


func _screen(p: Dictionary, at: Vector2) -> Vector2:
	return map.world_to_screen(BoxShape.point(p, at))


func press(screen: Vector2) -> bool:
	side = side_at(screen)
	if side == Vector2i.ZERO:
		return false
	_id = box()
	_start = BoxShape.pose(map.doc, _id)
	_grab = BoxShape.point(_start, Vector2(side)) - map.screen_to_world(screen)
	return true


func motion(w: Vector2, step: float, both: bool) -> void:
	if side == Vector2i.ZERO or not map.doc.has_entity(_id):
		return
	var lim := BoxShape.limits(map.doc.get_entity(_id).kind)
	BoxShape.write(map.doc, _id, BoxShape.dragged(_start, side, w + _grab, step, both, lim.x, lim.y))
	if bool(map.doc.get_entity(_id).props.get("fit", false)):  # shaped by hand from now on: its next change of level keeps this shape
		map.doc.set_property(_id, "fit", false)


func release() -> void:
	side = Vector2i.ZERO
	_id = ""


## The mouse pointer over a handle (the arrows along the way the edge moves on the screen), -1 = none here.
func cursor(screen: Vector2) -> int:
	var s := side if side != Vector2i.ZERO else side_at(screen)
	if s == Vector2i.ZERO:
		return -1
	var p := BoxShape.pose(map.doc, box())
	var d := _screen(p, Vector2(s)) - _screen(p, Vector2.ZERO)
	if s.x != 0 and s.y != 0:
		return Control.CURSOR_FDIAGSIZE if d.x * d.y > 0.0 else Control.CURSOR_BDIAGSIZE
	var a := absf(rad_to_deg(atan2(d.y, d.x)))
	if a < 22.5 or a > 157.5:
		return Control.CURSOR_HSIZE
	if absf(a - 90.0) < 22.5:
		return Control.CURSOR_VSIZE
	return Control.CURSOR_FDIAGSIZE if d.x * d.y > 0.0 else Control.CURSOR_BDIAGSIZE


func draw(canvas: CanvasItem) -> void:
	var id := box()
	if id == "":
		return
	var p := BoxShape.pose(map.doc, id)
	var ring := PackedVector2Array()
	for c: Vector2 in [Vector2(-1, -1), Vector2(1, -1), Vector2(1, 1), Vector2(-1, 1), Vector2(-1, -1)]:
		ring.append(_screen(p, c))
	canvas.draw_polyline(ring, Color(COL, 0.5), 1.0)
	for x in [-1, 0, 1]:
		for z in [-1, 0, 1]:
			if x == 0 and z == 0:
				continue
			var at := _screen(p, Vector2(x, z))
			var r := 4.0 if x != 0 and z != 0 else 3.0
			canvas.draw_rect(Rect2(at - Vector2(r, r), Vector2(r, r) * 2.0), ACTIVE if side == Vector2i(x, z) else COL)
			canvas.draw_rect(Rect2(at - Vector2(r, r), Vector2(r, r) * 2.0), Color(0, 0, 0, 0.7), false, 1.0)
	if side != Vector2i.ZERO:
		var s: Vector2 = p["size"]
		canvas.draw_string(ThemeDB.fallback_font, _screen(p, Vector2(side)) + Vector2(10, -8), "%.1f × %.1f m" % [s.x, s.y],
			HORIZONTAL_ALIGNMENT_LEFT, -1, 12, Color(1, 1, 0.8))
