class_name EntityLayer
extends MapLayer
## The entities: a marker per positioned entity (model footprint once it is big enough on screen, U2; a whole vanilla chaos object's
## extent as a dashed circle), the selection rings, and the curve kinds (road, rail, sea lane, river, patrol path, air spline) as polylines. A curve is picked by its LINE (<= CURVE_PICK_PX) and
## has no marker at its layer-corner origin; the selected one is drawn thicker and white. Names go to the label layer.

const MARKER_PICK_PX := 9.0
const CURVE_COLOURS := {"road": "b0b0b0", "rail": "e08050", "sea_lane": "40c8e0", "river": "5090ff", "patrol_path": "80e080", "air_spline": "e0e0ff"}


func _init() -> void:
	id = "entities"
	z = 40


# --- hit test --------------------------------------------------------------------------------

## A marker within MARKER_PICK_PX (the nearest; every positioned entity that is not a drawn curve), else the nearest curve line
## within CURVE_PICK_PX, else "".
func pick(map: MapView, screen: Vector2) -> String:
	var doc := map.doc
	var best := ""
	var best_d := MARKER_PICK_PX
	var curve := ""
	var curve_d := ShapeHandles.CURVE_PICK_PX
	var rl := map.layer("roads")
	var roads_hidden := rl != null and not rl.visible  # RD-7: a hidden road layer takes its roads out of the picking too
	for id_: String in doc.entities:
		if Curves.is_curve(doc, id_):
			if roads_hidden and (doc.entities[id_] as Entity).kind == "road":
				continue
			var hit := ShapeHandles.nearest_on_line(map, id_, screen)
			if not hit.is_empty() and hit["dist"] <= curve_d:
				curve_d = hit["dist"]
				curve = id_
			continue
		if not doc.has_pos(id_):
			continue
		var d := map.world_to_screen(doc.world_pos(id_)).distance_to(screen)
		if (doc.entities[id_] as Entity).kind == "landmark":
			d += 2.0  # HL: a building's landmark sits on the building's marker; a press there means the building
		if d <= best_d:
			best_d = d
			best = id_
	return best if best != "" else curve


# --- drawing ---------------------------------------------------------------------------------

var _doc: Document
var _pos: Dictionary = {}  ## id -> world X / Z of an entity with a position (false: none): made once, dropped when the entity or something it hangs under changes
var _parents: Dictionary = {}  ## ids that are the parent of an entity whose position was cached


func _bind(doc: Document) -> void:
	_doc = doc
	_pos = {}
	_parents = {}
	doc.bus.entity_added.connect(func(i: String) -> void: _pos.erase(i))
	doc.bus.entity_removed.connect(func(i: String) -> void: _pos.erase(i))
	doc.bus.entity_changed.connect(func(i: String, props: Array) -> void:
		_pos.erase(i)
		if _parents.has(i) and props.any(func(k: Variant) -> bool: return RoadLayer.TRANSFORM_KEYS.has(str(k))):
			_pos = {})


func _world_pos(doc: Document, id_: String):
	var v = _pos.get(id_)
	if v == null:
		v = doc.world_pos(id_) if doc.has_pos(id_) else false
		_pos[id_] = v
		var p: String = (doc.entities[id_] as Entity).parent
		while p != "" and doc.has_entity(p):
			_parents[p] = true
			p = (doc.entities[p] as Entity).parent
	return v


func draw(map: MapView) -> void:
	var doc := map.doc
	if doc != _doc:
		_bind(doc)
	var cull := Rect2(Vector2(-20, -20), map.size + Vector2(40, 40))
	var m := 20.0 / map.scale_px
	var a := map.screen_to_world(Vector2.ZERO)
	var b := map.screen_to_world(map.size)
	var wcull := Rect2(a, b - a).abs().grow(m)  # the same cull in metres: a marker off screen costs a dictionary read
	for id_: String in doc.entities:
		var e: Entity = doc.entities[id_]
		if e.kind == "road":  # RD-7: the roads are the road layer's (culled before their points are built, one toggle)
			continue
		var wp = _world_pos(doc, id_)
		if wp is bool:
			continue
		if Curves.is_curve(doc, id_):
			draw_curve(map, id_, e)
			continue
		if not wcull.has_point(wp):
			continue
		var p := map.world_to_screen(wp)
		if not cull.has_point(p):
			continue
		_draw_marker(map, id_, e, p)


func _marker_colour(kind: String) -> Color:
	match kind:
		"layer":
			return Color("e0b050")
		"building":
			return Color("ff9060")
		"group":
			return Color("a080ff")
		"prefab":  # S3D-F: a prefab copy (its parts are drawn as the objects they are)
			return Color("7fd18b")
		"light":
			return Color("ffe080")
	return Color("70c0ff")


func _draw_marker(map: MapView, id_: String, e: Entity, p: Vector2) -> void:
	var col := _marker_colour(e.kind)
	if e.kind == "layer":
		map.draw_line(p + Vector2(-8, 0), p + Vector2(8, 0), col, 2.0)
		map.draw_line(p + Vector2(0, -8), p + Vector2(0, 8), col, 2.0)
	else:
		var fp := Footprint.screen_points(map, id_)  # U2: model footprint turned by yaw once it is big enough on screen
		Footprint.draw(map, fp, col)
		if e.kind == "prop":
			_draw_whole_chaos(map, id_, p, col)
		if e.kind in ["parking_lot", "parked_vehicle"] and map.scale_px * Parking.CAR.y >= Footprint.MIN_PX:
			_draw_slots(map, id_, col)  # SP: the car of every slot the build writes (Parking = population_place.lot_slots)
		map.draw_circle(p, 4.0 if fp.is_empty() else 2.0, col)
	var sel := map.selection
	if id_ == sel.primary:
		map.draw_arc(p, 9.0, 0.0, TAU, 24, Color.WHITE, 2.0)
	elif sel.has(id_):
		map.draw_arc(p, 9.0, 0.0, TAU, 24, Color("60e0ff"), 2.0)
	var prio := LabelLayer.priority(e.kind)
	if id_ == sel.primary:
		prio = 200
	elif sel.has(id_):
		prio = 150
	if prio >= 150 or map.scale_px >= LabelLayer.min_scale(prio):
		map.label_layer.queue(map, map.doc.display_name(id_), p, prio, Color(1, 1, 1, 0.85), 12, "side")


## A chaos prop the build places as a whole vanilla object (its base, legs, debris: R3-k): a dashed circle of that object's measured
## size round it, once it is MIN_PX on screen (ChaosSection.whole_size; the parts' layout is the game's, not in the project).
func _draw_whole_chaos(map: MapView, id_: String, p: Vector2, col: Color) -> void:
	var r := ChaosSection.whole_size(map.doc, id_) * 0.5 * map.scale_px
	if r * 2.0 < Footprint.MIN_PX:
		return
	var n := clampi(int(r * TAU / 8.0), 12, 96)
	var dim := Color(col, 0.9)
	for i in n:
		if i % 2 == 0:
			map.draw_arc(p, r, TAU * i / n, TAU * (i + 1) / n, 3, dim, 2.0)


func _draw_slots(map: MapView, id_: String, col: Color) -> void:
	for sl: Array in Parking.entity_slots(map.doc, id_):
		var c := Parking.car_corners(sl[0], sl[1])
		var pts := PackedVector2Array()
		for w: Vector2 in c:
			pts.append(map.world_to_screen(w))
		pts.append(pts[0])
		map.draw_polyline(pts, Color(col, 0.8), 1.0)
		map.draw_line((pts[2] + pts[3]) / 2.0, (pts[0] + pts[1] + pts[2] + pts[3]) / 4.0, Color(col, 0.8), 1.0)  # the nose half: a tick from the centre to the front


static func _draw_road_preview(map: MapView, id_: String, line: PackedVector2Array) -> void:
	var band_px := RoadPreview.width_of(map.doc, id_) * map.scale_px
	if band_px > 3.0:
		map.draw_polyline(line, Color(1, 1, 1, 0.16), band_px)  # what the build rejects is the road check layer's (red), not guessed here


## One polyline per curve entity: [x, y, z] points in the entity's frame; a closed loop unless the kind / `closed` says otherwise.
static func draw_curve(map: MapView, id_: String, e: Entity) -> void:
	var line := PackedVector2Array()
	for w in Curves.world_points(map.doc, id_):
		line.append(map.world_to_screen(w))
	var n := line.size()
	var lo := line[0]
	var hi := line[0]
	for q in line:
		lo = Vector2(minf(lo.x, q.x), minf(lo.y, q.y))
		hi = Vector2(maxf(hi.x, q.x), maxf(hi.y, q.y))
	if not Rect2(lo, hi - lo).grow(4.0).intersects(Rect2(Vector2.ZERO, map.size)):
		return
	if Curves.is_closed(map.doc, id_):
		line.append(line[0])
	var sel := map.selection
	var col := Color(CURVE_COLOURS.get(e.kind, "b0b0b0"))
	var width := 1.5
	var prio := LabelLayer.priority(e.kind)
	if id_ == sel.primary:
		col = Color.WHITE
		width = 3.0
		prio = 200
	elif sel.has(id_):
		col = Color("60e0ff")
		width = 2.5
		prio = 150
	if id_ == sel.primary and e.kind == "road":  # the road's real width as a translucent band
		_draw_road_preview(map, id_, line)
	map.draw_polyline(line, col, width)
	for j in Junctions.entries(map.doc, id_):  # a ring where an end joins another line
		var k := Junctions.index_of((j as Dictionary).get("at"), n) if j is Dictionary else -1
		if k >= 0:
			map.draw_arc(line[k], 7.0, 0.0, TAU, 20, Color("ffd060"), 2.0)
	if prio >= 150 or map.scale_px >= LabelLayer.min_scale(prio):
		map.label_layer.queue(map, map.doc.display_name(id_), line[0], prio, Color(1, 1, 1, 0.85), 12, "side")
