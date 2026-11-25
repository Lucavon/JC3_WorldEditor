class_name PolygonLayer
extends MapLayer
## Region / province borders (G2): translucent fill per province, a coloured outline per region, labels, edges longer than the region
## tool allows drawn red, and the dashed default border of a region without `points` (the island's cell inset by `inset`).
## Click inside a polygon selects it (a region / province is never dragged as a whole; a settlement is, SL, with its children). Point
## editing is ShapeHandles'.

const REGION_COLOURS := ["4fb0ff", "ffb040", "6fd070", "e060c0", "b090ff", "e0e060"]
const MAX_EDGE := 256.0  ## m: the region tool refuses border points further apart
const OVERLAP_COLOUR := Color(1.0, 0.25, 0.22)
const OVERLAP_HATCH_PX := 9.0
const CELL12 := 4096.0  ## m: a LOD 12 cell; a region without `points` is the island's cell inset by `inset` (default 64)
const FILL_MAX := 800  ## corners: a province whose simplified outline has more is drawn without the tint (its triangulation would cost a frame)
const TRANSFORM_KEYS := ["pos", "yaw", "tilt", "roll", "parent", "origin"]

## RD-7 (frame times with Europe's 36,754 border points: this layer was 250 ms a frame, 3 fps at every zoom): a polygon's world points, box, centre, colour and over-long
## edges are made once and dropped when it (or what it hangs under) changes; the outline drawn is the one simplified to what a pixel can show (Douglas-Peucker, tolerance
## a power of two of metres, kept per level); the tint is a mesh triangulated once per level and drawn through a transform; a polygon off screen costs one box test.
var stats := {"polygons": 0, "drawn": 0, "built": 0, "points": 0, "ms": 0.0}  ## the last draw (the measurements read it)
var _doc: Document
var _cache: Dictionary = {}
var _ancestors: Dictionary = {}


func _init() -> void:
	id = "polygons"
	z = 30


func toggle_label() -> String:
	return "Regions and provinces"


# --- geometry (tests call these) --------------------------------------------------------------

func is_polygon(map: MapView, id_: String) -> bool:
	return Curves.is_polygon(map.doc, id_)


func polygon_world(map: MapView, id_: String) -> PackedVector2Array:
	return Curves.world_points(map.doc, id_) if is_polygon(map, id_) else PackedVector2Array()


## Colour of a region (by its index among the regions); a province takes its parent region's.
func colour_of(map: MapView, id_: String) -> Color:
	var e: Entity = map.doc.entities[id_]
	var region := id_ if e.kind == "region" else e.parent
	var k := maxi(0, map.doc.ids_of_kind("region").find(region))
	return Color(REGION_COLOURS[k % REGION_COLOURS.size()])


## True for a region that has no border loop of its own: the build then uses its layer's LOD 12 cell inset by `inset`.
func has_default_border(map: MapView, id_: String) -> bool:
	var e: Entity = map.doc.entities.get(id_)
	return e != null and e.kind == "region" and not is_polygon(map, id_)


## [nx, nz] LOD 12 cells of a layer's extent (terrain.cells, T2; [1, 1] when absent). Layer props may hold it nested or dotted.
func layer_cells(map: MapView, layer: String) -> Vector2:
	var e: Entity = map.doc.entities.get(layer)
	if e == null:
		return Vector2(1, 1)
	var c = e.props.get("terrain.cells")
	if c == null and e.props.get("terrain") is Dictionary:
		c = e.props["terrain"].get("cells")
	if c is Array and c.size() == 2:
		return Vector2(maxf(1.0, float(c[0])), maxf(1.0, float(c[1])))
	if c is Vector2:
		return Vector2(maxf(1.0, c.x), maxf(1.0, c.y))
	return Vector2(1, 1)


## World corners of that default border (the layer's cells from its origin, inset), clockwise from the north-west corner.
func default_border_world(map: MapView, id_: String) -> PackedVector2Array:
	var out := PackedVector2Array()
	var doc := map.doc
	var e: Entity = doc.entities.get(id_)
	if e == null or e.kind != "region":
		return out
	var o: Vector2 = doc.world_xf(e.parent)[0] if e.parent != "" else Vector2.ZERO
	var n := layer_cells(map, doc.layer_of(id_)) if doc.layer_of(id_) != "" else Vector2(1, 1)
	var ins := float(e.props.get("inset", 64.0))
	var far := Vector2(n.x * CELL12 - ins, n.y * CELL12 - ins)
	out.append(o + Vector2(ins, ins))
	out.append(o + Vector2(far.x, ins))
	out.append(o + far)
	out.append(o + Vector2(ins, far.y))
	return out


## Region / province under a world point (the smallest by bounding box: a province wins over its region), else "".
func pick_polygon(map: MapView, w: Vector2) -> String:
	var best := ""
	var best_area := INF
	for kind: String in Curves.POLYGON_KINDS:
		for id_: String in map.doc.ids_of_kind(kind):
			if not is_polygon(map, id_):
				continue
			var en := entry(map, id_)
			var r: Rect2 = en["box"]
			if not r.has_point(w) or not Geometry2D.is_point_in_polygon(w, en["pts"]):
				continue
			if r.get_area() < best_area:
				best_area = r.get_area()
				best = id_
	return best


func pick(map: MapView, screen: Vector2) -> String:
	return pick_polygon(map, map.screen_to_world(screen))


# --- drawing ---------------------------------------------------------------------------------

func draw(map: MapView) -> void:
	var t0 := Time.get_ticks_usec()
	if map.doc != _doc:
		_bind(map.doc)
	stats["built"] = 0
	stats["points"] = 0
	_draw_default_regions(map)
	var a := map.screen_to_world(Vector2(-8, -8))
	var b := map.screen_to_world(map.size + Vector2(8, 8))
	var view := Rect2(a, b - a).abs()
	var tol := tolerance_for(map.scale_px)
	var n := 0
	var drawn := 0
	# regions first, so the provinces and their labels sit on top
	for kind: String in Curves.POLYGON_KINDS:
		for id_: String in map.doc.ids_of_kind(kind):
			if not is_polygon(map, id_):
				continue
			n += 1
			var en := entry(map, id_)
			if not (en["box"] as Rect2).grow(2.0).intersects(view) and map.selection.primary != id_:
				continue
			_draw_polygon(map, id_, kind == "region", en, tol)
			drawn += 1
	_draw_overlaps(map, view)
	for kind: String in Curves.ZONE_KINDS:  # audio / detail / water areas that have a polygon: a thin outline and a faint fill
		for id_: String in map.doc.ids_of_kind(kind):
			if is_polygon(map, id_):
				_draw_zone(map, id_)
	stats["polygons"] = n
	stats["drawn"] = drawn
	stats["ms"] = float(Time.get_ticks_usec() - t0) / 1000.0


## The simplification tolerance for a zoom: the power of two of metres that is at least 1.5 px (1 m from 1 px a metre on).
static func tolerance_for(scale_px: float) -> float:
	return maxf(1.0, pow(2.0, ceilf(log(1.5 / maxf(scale_px, 0.000001)) / log(2.0))))


func _bind(doc: Document) -> void:
	_doc = doc
	_cache = {}
	_ancestors = {}
	doc.bus.entity_added.connect(func(i: String) -> void:
		_cache.erase(i)
		if doc.has_entity(i) and doc.get_entity(i).kind == "region":
			_cache = {})  # the colours follow the regions' order
	doc.bus.entity_removed.connect(func(i: String) -> void:
		_cache.erase(i)
		if _ancestors.has(i):
			_cache = {})
	doc.bus.entity_changed.connect(func(i: String, props: Array) -> void:
		if _cache.has(i):
			_cache.erase(i)
		elif _ancestors.has(i) and props.any(func(k: Variant) -> bool: return TRANSFORM_KEYS.has(str(k))):
			_cache = {})


## The cached geometry of a polygon (built on first use): {pts (world), box, centre, bad (pairs of world points more than MAX_EDGE apart), col, lods: {tol: {pts, mesh}}}.
func entry(map: MapView, id_: String) -> Dictionary:
	if map.doc != _doc:
		_bind(map.doc)
	if _cache.has(id_):
		return _cache[id_]
	var pts := polygon_world(map, id_)
	var lo := pts[0]
	var hi := pts[0]
	var sum := Vector2.ZERO
	var bad := PackedVector2Array()
	for i in pts.size():
		var q := pts[i]
		lo = Vector2(minf(lo.x, q.x), minf(lo.y, q.y))
		hi = Vector2(maxf(hi.x, q.x), maxf(hi.y, q.y))
		sum += q
		var nx := pts[(i + 1) % pts.size()]
		if q.distance_to(nx) > MAX_EDGE:
			bad.append(q)
			bad.append(nx)
	var en := {"pts": pts, "box": Rect2(lo, hi - lo), "centre": sum / float(pts.size()), "bad": bad, "col": colour_of(map, id_), "lods": {}}
	_cache[id_] = en
	var p: String = map.doc.get_entity(id_).parent
	while p != "" and map.doc.has_entity(p):
		_ancestors[p] = true
		p = map.doc.get_entity(p).parent
	stats["built"] = int(stats["built"]) + 1
	return en


## The outline simplified to `tol` metres (and the triangulated tint when it is small enough), kept per tolerance.
func lod(en: Dictionary, tol: float) -> Dictionary:
	var lods: Dictionary = en["lods"]
	if lods.has(tol):
		return lods[tol]
	var pts := simplify_ring(en["pts"], tol)
	var l := {"pts": pts, "mesh": null}
	if pts.size() >= 3 and pts.size() <= FILL_MAX:
		var idx := Geometry2D.triangulate_polygon(pts)
		if not idx.is_empty():
			var arrays := []
			arrays.resize(Mesh.ARRAY_MAX)
			arrays[Mesh.ARRAY_VERTEX] = pts
			arrays[Mesh.ARRAY_INDEX] = idx
			var mesh := ArrayMesh.new()
			mesh.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, arrays)
			l["mesh"] = mesh
	lods[tol] = l
	return l


## Douglas-Peucker on a closed ring: the points that stay are those further than `tol` from the line between their neighbours kept so far.
static func simplify_ring(pts: PackedVector2Array, tol: float) -> PackedVector2Array:
	var n := pts.size()
	if n <= 8 or (tol <= 1.0 and n <= 64):
		return pts
	var far := 0
	var best := -1.0
	for i in n:
		var d := pts[0].distance_squared_to(pts[i])
		if d > best:
			best = d
			far = i
	var keep := PackedByteArray()
	keep.resize(n)
	keep[0] = 1
	keep[far] = 1
	var stack: Array = [[0, far], [far, n]]  # the ring's two halves; index n is point 0 again
	while not stack.is_empty():
		var seg: Array = stack.pop_back()
		var i0: int = seg[0]
		var i1: int = seg[1]
		if i1 - i0 < 2:
			continue
		var a := pts[i0]
		var b := pts[i1 % n]
		var ab := b - a
		var l2 := ab.length_squared()
		var worst := -1.0
		var wi := -1
		for k in range(i0 + 1, i1):
			var q := pts[k]
			var d2 := q.distance_squared_to(a) if l2 < 0.000001 else q.distance_squared_to(a + ab * clampf((q - a).dot(ab) / l2, 0.0, 1.0))
			if d2 > worst:
				worst = d2
				wi = k
		if worst > tol * tol:
			keep[wi] = 1
			stack.append([i0, wi])
			stack.append([wi, i1])
	var out := PackedVector2Array()
	for i in n:
		if keep[i] == 1:
			out.append(pts[i])
	return out if out.size() >= 3 else pts


func _centre(line: PackedVector2Array) -> Vector2:
	var c := Vector2.ZERO
	for p in line:
		c += p
	return c / line.size()


func _screen_of(map: MapView, world: PackedVector2Array) -> PackedVector2Array:
	var out := PackedVector2Array()
	for w in world:
		out.append(map.world_to_screen(w))
	return out


func _draw_polygon(map: MapView, id_: String, is_region: bool, en: Dictionary, tol: float) -> void:
	var e: Entity = map.doc.entities[id_]
	var picked := map.selection.primary == id_
	var col: Color = en["col"]
	var l := lod(en, tol)
	var line := _screen_of(map, l["pts"])
	stats["points"] = int(stats["points"]) + line.size()
	if not is_region and l["mesh"] != null:
		var s := map.scale_px
		map.draw_mesh(l["mesh"], null, Transform2D(Vector2(s, 0.0), Vector2(0.0, s), map.world_to_screen(Vector2.ZERO)), Color(col, 0.3 if picked else 0.16))
	var closed := line.duplicate()
	closed.append(line[0])
	map.draw_polyline(closed, Color(col, 0.9 if picked else 0.7), 3.0 if is_region else 1.5)
	var bad: PackedVector2Array = en["bad"]
	for i in range(0, bad.size(), 2):  # edges the region tool would refuse (> 256 m between points)
		map.draw_line(map.world_to_screen(bad[i]), map.world_to_screen(bad[i + 1]), Color("ff4040"), 3.0)
	var label := str(e.props.get("label", e.props.get("name", "")))
	if label != "" and (not is_region or picked or map.scale_px < 0.2):
		var centre := map.world_to_screen(en["centre"])
		var top := centre if not is_region else Vector2(centre.x, _screen_top(line) + 14.0)
		map.label_layer.queue(map, label, top, (60 if is_region else 70) if not picked else 190, Color(col.lightened(0.4), 0.95), 13 if not is_region else 12, "centre")


## UF-6: where borders overlap: hatched, with an outline and a word (never colour alone). The rule behind it marks both borders (BorderOverlap.rule).
func _draw_overlaps(map: MapView, view: Rect2) -> void:
	for ov: Dictionary in BorderOverlap.of(map.doc).all_pieces():
		var poly: PackedVector2Array = ov["poly"]
		if not BorderOverlap.box_of(poly).intersects(view):
			continue
		var sp := PackedVector2Array()
		for q: Vector2 in poly:
			sp.append(map.world_to_screen(q))
		var box := BorderOverlap.box_of(sp)
		var span := box.size.x + box.size.y
		var s := -box.size.y
		while s < box.size.x and span < 6000.0:  # (a piece far bigger than the window has its outline and word)
			var a := box.position + Vector2(s, 0.0)
			for seg: PackedVector2Array in Geometry2D.intersect_polyline_with_polygon(PackedVector2Array([a, a + Vector2(box.size.y, box.size.y)]), sp):
				map.draw_line(seg[0], seg[1], OVERLAP_COLOUR, 1.5)
			s += OVERLAP_HATCH_PX
		var closed := sp.duplicate()
		closed.append(sp[0])
		map.draw_polyline(closed, OVERLAP_COLOUR, 2.0)
		map.label_layer.queue(map, "ⓧ overlap", map.world_to_screen(ov["centre"]), 200, OVERLAP_COLOUR, 13, "centre")


## Regions without points (the plain island, G2 default): a dashed, not editable outline of the default border, labelled with the
## province name the build writes for it.
func _draw_default_regions(map: MapView) -> void:
	for id_: String in map.doc.ids_of_kind("region"):
		if not has_default_border(map, id_):
			continue
		var e: Entity = map.doc.entities[id_]
		var picked := map.selection.primary == id_
		var col := colour_of(map, id_)
		var line := _screen_of(map, default_border_world(map, id_))
		var centre := _centre(line)
		if Geometry2D.triangulate_polygon(line).is_empty():
			continue
		map.draw_colored_polygon(line, Color(col, 0.3 if picked else 0.16))
		for i in line.size():
			map.draw_dashed_line(line[i], line[(i + 1) % line.size()], Color(col, 0.9 if picked else 0.7), 3.0, 10.0)
		var label := str(e.props.get("province_label", e.props.get("label", "")))
		if label != "":
			map.label_layer.queue(map, label, centre, 190 if picked else 70, Color(col.lightened(0.4), 0.95), 13, "centre")


static func _screen_top(line: PackedVector2Array) -> float:
	var y := INF
	for p in line:
		y = minf(y, p.y)
	return y


func _draw_zone(map: MapView, id_: String) -> void:
	var line := _screen_of(map, Curves.world_points(map.doc, id_))
	if line.size() < 3:
		return
	var picked := map.selection.primary == id_
	var col := Color(Curves.ZONE_COLOUR)
	if Geometry2D.triangulate_polygon(line).size() >= 3:
		map.draw_colored_polygon(line, Color(col, 0.14 if not picked else 0.25))
	line.append(line[0])
	map.draw_polyline(line, Color.WHITE if picked else col, 2.5 if picked else 1.5)
