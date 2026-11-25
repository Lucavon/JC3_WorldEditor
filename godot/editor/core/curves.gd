class_name Curves
extends RefCounted
## Which entities are curves (road, rail, ...) or polygons (region / province borders), their world points and whether the line closes back
## on itself. The one copy: the map's ShapeHandles and layers, PlayFlow, AlongCurve and Placement all use it (core never reaches into ui/, so
## the projection of `nearest_on_line` is passed in as Callables). No state.

const CURVE_KINDS := ["road", "rail", "sea_lane", "river", "patrol_path", "air_spline"]
const POLYGON_KINDS := ["region", "province", "settlement"]
const ZONE_KINDS := ["audio_zone", "detail_zone", "water_area"]  ## areas with a polygon outline when `shape` is "polygon" and `points` (>= 3) are set (else a circle / box)
const ZONE_COLOUR := "e0c060"


## A region / province / audio, detail or water area with at least 3 border points.
static func is_polygon(doc: Document, id: String) -> bool:
	var e: Entity = doc.entities.get(id)
	if e == null or not (POLYGON_KINDS.has(e.kind) or ZONE_KINDS.has(e.kind)):
		return false
	if ZONE_KINDS.has(e.kind) and str(e.props.get("shape", "circle")) != "polygon":
		return false
	var pts = e.props.get("points")
	return pts is Array and pts.size() >= 3


## The corners of a zone's current circle (12-gon) or box outline as `points` values ([x, 0, z] in the entity's frame): what choosing the shape
## "polygon" starts from. Empty for other kinds.
static func outline_points(doc: Document, id: String) -> Array:
	var e: Entity = doc.entities.get(id)
	var out: Array = []
	if e == null or not ZONE_KINDS.has(e.kind):
		return out
	var size = e.props.get("size")
	if size is Vector2 and not (e.props.get("radius") is float):  # the shape is already "polygon" here: a zone that has a size and no radius was a box
		var s: Vector2 = size
		for c: Vector2 in [Vector2(-1, -1), Vector2(1, -1), Vector2(1, 1), Vector2(-1, 1)]:
			out.append([c.x * s.x * 0.5, 0.0, c.y * s.y * 0.5])
		return out
	var r := float(e.props.get("radius", 50.0))
	for i in 12:
		var a := TAU * i / 12.0
		out.append([snappedf(cos(a) * r, 0.01), 0.0, snappedf(sin(a) * r, 0.01)])
	return out


## A curve kind with at least 2 points.
static func is_curve(doc: Document, id: String) -> bool:
	var e: Entity = doc.entities.get(id)
	if e == null or not CURVE_KINDS.has(e.kind):
		return false
	var pts = e.props.get("points")
	return pts is Array and pts.size() >= 2


## World X/Z of an entity's points (they are in the entity's frame); empty when it is neither a polygon nor a curve.
static func world_points(doc: Document, id: String) -> PackedVector2Array:
	var out := PackedVector2Array()
	if not (is_polygon(doc, id) or is_curve(doc, id)):
		return out
	var xf: Array = doc.world_xf(id)
	for pt in doc.get_entity(id).props["points"]:
		out.append(xf[0] + Document.rot(Document.xz(pt), xf[1]))
	return out


## Does the road lie on the natural ground (`"terrain": "follow"`, the default of a new road)? Its points have no height of their own:
## the build and the live worker put each on the ground (the builder's rule, tools/re/r6_track.py `curve_follows`).
static func follows_ground(doc: Document, id: String) -> bool:
	var e: Entity = doc.entities.get(id)
	return e != null and e.kind == "road" and str(e.props.get("terrain", "graded")) == "follow"


## Does the line close back to its first point? Polygons always; roads / sea lanes / rivers unless `closed: false`; rails always;
## patrol paths and air splines never (R2-R4).
static func is_closed(doc: Document, id: String) -> bool:
	var e: Entity = doc.entities.get(id)
	if e == null:
		return false
	if POLYGON_KINDS.has(e.kind) or ZONE_KINDS.has(e.kind):
		return true
	return e.kind != "patrol_path" and e.kind != "air_spline" and bool(e.props.get("closed", true))


## The point of the line nearest to a screen position: {dist (px), point (world X/Z on the line), index (segment start)}; {} for no line.
## `to_screen(world: Vector2) -> Vector2` and `to_world(screen: Vector2) -> Vector2` are the view's projection.
static func nearest_on_line(doc: Document, id: String, screen: Vector2, to_screen: Callable, to_world: Callable) -> Dictionary:
	var pts := world_points(doc, id)
	if pts.size() < 2:
		return {}
	var n := pts.size() if is_closed(doc, id) else pts.size() - 1
	var best := {}
	var best_d := INF
	for i in n:
		var a: Vector2 = to_screen.call(pts[i])
		var b: Vector2 = to_screen.call(pts[(i + 1) % pts.size()])
		var q := Geometry2D.get_closest_point_to_segment(screen, a, b)
		var d := q.distance_to(screen)
		if d < best_d:
			best_d = d
			best = {"dist": d, "point": to_world.call(q), "index": i}
	return best
