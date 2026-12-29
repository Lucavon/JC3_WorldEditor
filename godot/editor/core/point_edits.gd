class_name PointEdits
extends RefCounted
## The document side of editing a line's or a border's points, with no view: the map's handles (ui/map/shape_handles.gd) and the game's road
## handles (LiveRoads, RL-6: the `rl_edit` events of a drag in the running game) run the SAME edits. The caller owns the undo step
## (Document.begin_interaction ... end_interaction) and the view's parts: snapping in screen pixels, a border's shared points, call-outs.
## Pure static helpers over a Document, no state.

const MIN_LOOP_POINTS := 4  ## a region / province keeps at least this many border points (the build wants a real polygon)
const PIN_NEAR_M := 0.6  ## a road's pin belongs to the point this close to it seen from above (tools/re/sculpt3d_surface.py PIN_NEAR)


## Local point value for a world X/Z in the entity's frame, in the same representation as the entity's current points (y kept).
static func local_point(doc: Document, id: String, w: Vector2, like):
	var xf: Array = doc.world_xf(id)
	var l := Document.rot(w - xf[0], -xf[1])
	l = Vector2(snappedf(l.x, 0.01), snappedf(l.y, 0.01))
	if like is Vector3:
		return Vector3(l.x, like.y, l.y)
	if like is Array and like.size() == 3:
		return [l.x, like[1], l.y]
	return [l.x, l.y]


## The same with a world height (the game's vertical drag): the point's y becomes `world_y` in the entity's frame (lines are not tilted).
static func local_point_y(doc: Document, id: String, w: Vector2, world_y: float, like):
	var p = local_point(doc, id, w, like)
	var y := snappedf(world_y - (doc.world_xf3(id)[0] as Vector3).y, 0.01)
	if p is Vector3:
		p.y = y
	elif p is Array and p.size() == 3:
		p[1] = y
	return p


## A point like `a` whose height is the middle of a's and b's (a new point between two keeps the line's course).
static func mid_height(a, b):
	if a is Vector3 and b is Vector3:
		return Vector3(a.x, (a.y + b.y) * 0.5, a.z)
	if a is Array and b is Array and a.size() == 3 and b.size() == 3:
		return [a[0], (float(a[1]) + float(b[1])) * 0.5, a[2]]
	return a


## At least this many points stay (a border: MIN_LOOP_POINTS; a curve: what drawing it needs).
static func min_points(doc: Document, id: String) -> int:
	if Curves.is_polygon(doc, id):
		return 3 if Curves.ZONE_KINDS.has(doc.get_entity(id).kind) else MIN_LOOP_POINTS
	return Placement.min_points(doc.get_entity(id).kind, Curves.is_closed(doc, id))


## The junction rows of `id` and of the lines joined to it after a point was inserted (delta 1) or removed (delta -1) at `index` (Junctions.reindex).
static func reindex(doc: Document, id: String, index: int, delta: int) -> void:
	for ed: Array in Junctions.reindex(doc, id, index, delta):
		doc.set_property(ed[0], "junctions", ed[1] if not (ed[1] as Array).is_empty() else Absent.instance, false)


## The join of the end `end_` ("start" / "end") of line `id` (n points): `join` = what Junctions.candidate found there, {} = none (a join that
## sat on that end is dropped).
static func write_join(doc: Document, id: String, end_: String, join: Dictionary, n: int) -> void:
	var list := Junctions.entries(doc, id)
	var nl := list
	if join.is_empty():
		nl = Junctions.without_end(list, end_, n)
	else:
		nl = Junctions.with_end(list, end_, {Junctions.KEYS[doc.get_entity(id).kind]: join["name"], "point": join["point"]}, n)
	if Schemas.same(nl, list):
		return
	doc.set_property(id, "junctions", nl if not nl.is_empty() else Absent.instance)


## Point i to world X/Z `w` (its height kept; `world_y` = a new world height): one SetProperty on `points`, merged while an interaction lasts.
## False when i is out of range.
static func move(doc: Document, id: String, i: int, w: Vector2, world_y: float = NAN) -> bool:
	var pts: Array = doc.get_entity(id).props["points"].duplicate()
	if i < 0 or i >= pts.size():
		return false
	pts[i] = local_point(doc, id, w, pts[i]) if is_nan(world_y) else local_point_y(doc, id, w, world_y, pts[i])
	doc.set_property(id, "points", pts)
	for r: Array in Junctions.rows_onto(doc, id):  # the ends joined onto this point come with it (else the build refuses the gap)
		if int(r[2]) == i:
			var other: Array = doc.get_entity(r[0]).props["points"].duplicate()
			var k := Junctions.index_of((r[1] as Dictionary).get("at"), other.size())
			if k >= 0:
				other[k] = local_point(doc, r[0], w, other[k]) if is_nan(world_y) else local_point_y(doc, r[0], w, world_y, other[k])
				doc.set_property(r[0], "points", other)
	pin(doc, id, i)
	return true


## Does a stroke of the layer's 3D sculpt reach world X/Z `w`?
static func sculpted(doc: Document, layer: String, w: Vector2) -> bool:
	var st = doc.sculpt3d.get(layer)
	return st != null and not (st as Sculpt3dStore).touching(Rect2(w - Vector2.ONE, Vector2.ONE * 2.0)).is_empty()


## Point i of a terrain-following road (and the ends joined onto it) keeps the level `world_y` it was put on in the game: its `pins`. Only where the
## 3D sculpt can have several floors over each other; elsewhere the ground has one. NAN (an edit on the map, which shows no levels) sets none.
## Pins that no point lies at any more go.
static func pin(doc: Document, id: String, i: int, world_y: float = NAN) -> void:
	_pin_one(doc, id, i, world_y)
	for r: Array in Junctions.rows_onto(doc, id):
		if int(r[2]) == i:
			_pin_one(doc, r[0], Junctions.index_of((r[1] as Dictionary).get("at"), (doc.get_entity(r[0]).props["points"] as Array).size()), world_y)


static func _pin_one(doc: Document, id: String, i: int, world_y: float) -> void:
	var e := doc.get_entity(id)
	if e.kind != "road" or not e.props.get("points") is Array:
		return
	var old: Array = e.props["pins"] if e.props.get("pins") is Array else []
	var pts: Array = e.props["points"]
	var sets := not is_nan(world_y) and i >= 0 and i < pts.size() and str(e.props.get("terrain", "")) == "follow"
	var w := Vector2.ZERO
	if sets:
		w = Curves.world_points(doc, id)[i]
		sets = sculpted(doc, doc.layer_of(id), w)
	if old.is_empty() and not sets:
		return
	var near := func(a, b) -> bool: return Document.xz(a).distance_to(Document.xz(b)) <= PIN_NEAR_M
	var out := old.filter(func(p) -> bool: return not (sets and near.call(p, pts[i])) and pts.any(func(q) -> bool: return near.call(p, q)))
	if sets:
		out.append(local_point_y(doc, id, w, world_y, pts[i]))
	if not Schemas.same(out, old):
		doc.set_property(id, "pins", out if not out.is_empty() else Absent.instance)


## The joins at point k of line `id` go: its own rows and the other lines' onto that point (the points stay where they are). False = none there.
static func unjoin(doc: Document, id: String, k: int) -> bool:
	var drop := {}
	var n := (doc.get_entity(id).props.get("points", []) as Array).size()
	for j in Junctions.entries(doc, id):
		if j is Dictionary and Junctions.index_of((j as Dictionary).get("at"), n) == k:
			drop[id] = (drop.get(id, []) as Array) + [j]
	for r: Array in Junctions.rows_onto(doc, id):
		if int(r[2]) == k:
			drop[r[0]] = (drop.get(r[0], []) as Array) + [r[1]]
	for line: String in drop:
		var nl: Array = Junctions.entries(doc, line).filter(func(j) -> bool: return not (drop[line] as Array).has(j))
		doc.set_property(line, "junctions", nl if not nl.is_empty() else Absent.instance, false)
	return not drop.is_empty()


## A new point at index `at` (between at - 1 and at; at = n on a loop closes it) at world X/Z `w`, the height of the middle of its neighbours;
## the junction rows follow (reindex).
static func insert(doc: Document, id: String, at: int, w: Vector2) -> void:
	var pts: Array = doc.get_entity(id).props["points"].duplicate()
	var prev = pts[(at - 1) % pts.size()]
	var next = pts[at % pts.size()]
	pts.insert(at, local_point(doc, id, w, mid_height(prev, next)))
	doc.set_property(id, "points", pts, false)
	reindex(doc, id, at, 1)


## A point before the start (`at_start`) or after the end of an open line at world X/Z `w` (the height of the end it grows from). The join that
## sat on that end stays on its old point (reindex); `join` = what Junctions.candidate found for the new end ({} = none: it lands at `w`).
## Returns the new point's index, -1 when the line has no open end.
static func extend(doc: Document, id: String, at_start: bool, w: Vector2, join: Dictionary = {}) -> int:
	var pts: Array = doc.get_entity(id).props["points"].duplicate()
	if pts.size() < 2 or Curves.is_closed(doc, id):
		return -1
	if not join.is_empty():
		w = join["w"]
	var p = local_point(doc, id, w, pts[0] if at_start else pts[pts.size() - 1])
	if at_start:
		pts.insert(0, p)
	else:
		pts.append(p)
	doc.set_property(id, "points", pts, false)
	var at := 0 if at_start else pts.size() - 1
	reindex(doc, id, at, 1)
	if not join.is_empty():
		write_join(doc, id, "start" if at_start else "end", join, pts.size())
	return at


## Point i removed (unless only min_points are left); the junction rows follow. False = nothing removed.
static func remove(doc: Document, id: String, i: int) -> bool:
	var pts: Array = doc.get_entity(id).props["points"].duplicate()
	if pts.size() <= min_points(doc, id) or i < 0 or i >= pts.size():
		return false
	pts.remove_at(i)
	doc.set_property(id, "points", pts, false)
	pin(doc, id, -1)
	reindex(doc, id, i, -1)
	return true
