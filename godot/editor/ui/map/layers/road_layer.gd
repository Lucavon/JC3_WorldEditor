class_name RoadLayer
extends MapLayer
## RD-7: the roads of the project, drawn the way a 600-road network needs. A road used to be flattened to screen points before it was known to be on screen
## (EntityLayer rebuilt every road's point list on every redraw: 25 ms a frame for 505 roads at the whole-map zoom). Now each road's world points, box and junction
## nodes are made once (dropped when the road or a parent of it changes); the roads in view are drawn from them through ONE canvas transform (no per-point work in
## script), a road under MIN_PX on screen is skipped, and only the selected roads take the full path of EntityLayer.draw_curve (the width band, labels). View > Layers >
## Roads switches it; with it off the roads are not drawn and not picked.

const MIN_PX := 2.5  ## a road whose box is smaller than this on both sides on screen is not drawn
const RING_MIN_SCALE := 0.04  ## px per metre from which the rings at junctions are drawn (at the whole-map zoom they are a yellow smear)
const TRANSFORM_KEYS := ["pos", "yaw", "tilt", "roll", "parent", "origin"]  # "origin": a layer sits where its origin says

var stats := {"roads": 0, "drawn": 0, "built": 0, "ms": 0.0}  ## the last draw: roads in the project, drawn, geometries built, milliseconds (the measurements and the suites read it)
var _doc: Document
var _ids: Array = []
var _geo: Dictionary = {}  ## road id -> {box: Rect2 (world X / Z), pts: PackedVector2Array (world), junc: PackedVector2Array (world points where an end joins another line)}
var _ancestors: Dictionary = {}  ## ids of the parents of the roads: moving one moves the roads under it


func _init() -> void:
	id = "roads"
	z = 39  # under the entities' markers, over the polygons
	visible = true


func toggle_label() -> String:
	return "Roads"


func _bind(doc: Document) -> void:
	_doc = doc
	_ids = []
	_geo = {}
	_ancestors = {}
	for e: Entity in doc.entities.values():
		if e.kind == "road":
			_ids.append(e.id)
	doc.bus.entity_added.connect(func(i: String) -> void:
		if doc.has_entity(i) and doc.get_entity(i).kind == "road" and not _ids.has(i):
			_ids.append(i))
	doc.bus.entity_removed.connect(func(i: String) -> void:
		_ids.erase(i)
		_geo.erase(i))
	doc.bus.entity_changed.connect(func(i: String, props: Array) -> void:
		if _geo.has(i):
			_geo.erase(i)
		elif _ancestors.has(i) and props.any(func(k: Variant) -> bool: return TRANSFORM_KEYS.has(str(k))):
			_geo = {})


## The geometry of a road (made once).
func geo_of(id_: String) -> Dictionary:
	if _geo.has(id_):
		return _geo[id_]
	var pts := Curves.world_points(_doc, id_)
	var r := Rect2()
	if pts.size() > 0:
		var lo := pts[0]
		var hi := pts[0]
		for q in pts:
			lo = Vector2(minf(lo.x, q.x), minf(lo.y, q.y))
			hi = Vector2(maxf(hi.x, q.x), maxf(hi.y, q.y))
		r = Rect2(lo, hi - lo)
	var junc := PackedVector2Array()
	for j in Junctions.entries(_doc, id_):
		var k := Junctions.index_of((j as Dictionary).get("at"), pts.size()) if j is Dictionary else -1
		if k >= 0 and k < pts.size():
			junc.append(pts[k])
	var g := {"box": r, "pts": pts, "junc": junc}
	_geo[id_] = g
	var p: String = _doc.get_entity(id_).parent
	while p != "" and _doc.has_entity(p):
		_ancestors[p] = true
		p = _doc.get_entity(p).parent
	stats["built"] = int(stats["built"]) + 1
	return g


## The world box of a road.
func box_of(id_: String) -> Rect2:
	return geo_of(id_)["box"]


## The roads to draw for the map's view, in document order: the box is on screen and at least MIN_PX across (the selected road always). Builds no screen point.
func visible_roads(map: MapView) -> Array:
	if map.doc != _doc:
		_bind(map.doc)
	stats["built"] = 0
	var a := map.screen_to_world(Vector2(-6, -6))
	var b := map.screen_to_world(map.size + Vector2(6, 6))
	var view := Rect2(a, b - a).abs()
	var px := map.scale_px
	var primary := map.selection.primary
	var out: Array = []
	for id_: String in _ids:
		var bx := box_of(id_)
		if id_ != primary and bx.size.x * px < MIN_PX and bx.size.y * px < MIN_PX:
			continue
		if bx.grow(1.0).intersects(view):
			out.append(id_)
	return out


func draw(map: MapView) -> void:
	var t0 := Time.get_ticks_usec()
	var ids := visible_roads(map)
	var s := map.scale_px
	var col := Color(EntityLayer.CURVE_COLOURS["road"])
	var sel := map.selection
	var special: Array = []
	map.draw_set_transform(map.world_to_screen(Vector2.ZERO), 0.0, Vector2(s, s))  # world metres in, pixels out: no per-point script work
	for id_: String in ids:
		if id_ == sel.primary or sel.has(id_):
			special.append(id_)
			continue
		var pts: PackedVector2Array = geo_of(id_)["pts"]
		if pts.size() >= 2:
			map.draw_polyline(pts if not Curves.is_closed(_doc, id_) else _closed(pts), col, 1.5 / s)
	map.draw_set_transform(Vector2.ZERO, 0.0, Vector2.ONE)
	var rings := s >= RING_MIN_SCALE
	var labels := s >= LabelLayer.min_scale(LabelLayer.priority("road"))
	if rings or labels:
		for id_: String in ids:
			if special.has(id_):
				continue
			var g := geo_of(id_)
			if rings:
				for w: Vector2 in g["junc"]:
					map.draw_arc(map.world_to_screen(w), 7.0, 0.0, TAU, 20, Color("ffd060"), 2.0)
			if labels and (g["pts"] as PackedVector2Array).size() > 0:
				map.label_layer.queue(map, _doc.display_name(id_), map.world_to_screen((g["pts"] as PackedVector2Array)[0]), LabelLayer.priority("road"), Color(1, 1, 1, 0.85), 12, "side")
	for id_: String in special:  # the selection: the real width, the white line, the handles' rings
		EntityLayer.draw_curve(map, id_, _doc.get_entity(id_))
	stats["roads"] = _ids.size()
	stats["drawn"] = ids.size()
	stats["ms"] = float(Time.get_ticks_usec() - t0) / 1000.0


static func _closed(pts: PackedVector2Array) -> PackedVector2Array:
	var c := pts.duplicate()
	c.append(pts[0])
	return c
