class_name BoxShape
extends RefCounted
## The kinds that are a rectangle on the map (water box, pad, box-shaped areas, occluders): their size along their own X and Z, and the
## resize by a dragged edge or corner (the opposite one stays where it is). One implementation for every kind and every view; the map's
## handles are ui/map/box_handles.gd.

## kind -> [the prop that holds the size, how often it goes into the full side]
const SIZE_KEY := {"water_box": ["size", 1.0], "pad": ["size", 1.0], "audio_zone": ["size", 1.0], "detail_zone": ["size", 1.0],
	"water_area": ["size", 1.0], "ao_volume": ["size", 1.0], "occluder": ["half_extents", 2.0], "terrain_occluder": ["half_extents", 2.0]}
const FREE_STEP := 0.1  ## m: a side is rounded to this with the grid off


## The full sides (m) along the entity's own X and Z; Vector2.ZERO = not a box on the map (another kind, a circle, a tilted box).
static func size_of(doc: Document, id: String) -> Vector2:
	var e: Entity = doc.get_entity(id)
	if e == null or not SIZE_KEY.has(e.kind) or not doc.has_pos(id):
		return Vector2.ZERO
	if Curves.ZONE_KINDS.has(e.kind) and str(e.props.get("shape", "circle")) != "box":
		return Vector2.ZERO
	for k in ["tilt", "roll"]:
		if absf(float(e.props.get(k, 0.0))) > 0.01:
			return Vector2.ZERO
	var s = e.props.get(SIZE_KEY[e.kind][0])
	var f: float = SIZE_KEY[e.kind][1]
	if s is Vector2:
		return s * f
	if s is Vector3:
		return Vector2(s.x, s.z) * f
	if s is Array and s.size() >= 2:
		return Vector2(float(s[0]), float(s[s.size() - 1])) * f
	return Vector2.ZERO


## {centre, yaw, size}: the box in the world (X/Z, degrees), what a drag starts from.
static func pose(doc: Document, id: String) -> Dictionary:
	var xf: Array = doc.world_xf(id)
	return {"centre": xf[0], "yaw": float(xf[1]), "size": size_of(doc, id)}


## The world point of a side or corner: `at` = (-1 / 0 / 1, -1 / 0 / 1) along the box's own X and Z.
static func point(p: Dictionary, at: Vector2) -> Vector2:
	return p["centre"] + Document.rot(at * (p["size"] as Vector2) * 0.5, p["yaw"])


## The pose after the side / corner `side` was dragged to world w: the opposite side stays, or the centre when `both`. The sides are
## whole steps and stay inside lo..hi.
static func dragged(p: Dictionary, side: Vector2i, w: Vector2, step: float, both: bool, lo: float, hi: float) -> Dictionary:
	var l := Document.rot(w - (p["centre"] as Vector2), -float(p["yaw"]))
	var size: Vector2 = p["size"]
	var shift := Vector2.ZERO
	for a in 2:
		if side[a] == 0:
			continue
		var fixed: float = -side[a] * (p["size"] as Vector2)[a] * 0.5
		var full := side[a] * l[a] * 2.0 if both else side[a] * (l[a] - fixed)
		size[a] = clampf(snappedf(full, step), lo, hi)
		if not both:
			shift[a] = fixed + side[a] * size[a] * 0.5
	return {"centre": (p["centre"] as Vector2) + Document.rot(shift, p["yaw"]), "yaw": p["yaw"], "size": size}


## [smallest, largest] full side of the kind (its schema's range).
static func limits(kind: String) -> Vector2:
	var d := Schemas.prop_def(kind, SIZE_KEY[kind][0])
	var f: float = SIZE_KEY[kind][1]
	return Vector2(maxf(float(d.get("min", 1.0)) * f, 0.1), float(d.get("max", 8192.0)) * f)


## Writes a pose: the size in the prop's own representation, the position through MoveRules. In an interaction a whole drag is one step.
static func write(doc: Document, id: String, p: Dictionary) -> void:
	var e: Entity = doc.get_entity(id)
	var key: String = SIZE_KEY[e.kind][0]
	var s: Vector2 = (p["size"] as Vector2) / float(SIZE_KEY[e.kind][1])
	var cur = e.props.get(key)
	var v: Variant
	if cur is Vector2:
		v = s
	elif cur is Vector3:
		v = Vector3(s.x, cur.y, s.y)
	elif cur is Array and cur.size() == 3:
		v = [s.x, cur[1], s.y]
	else:
		v = [s.x, s.y]
	doc.set_property(id, key, v)
	MoveRules.move(doc, id, doc.local_from_world(id, p["centre"]))
