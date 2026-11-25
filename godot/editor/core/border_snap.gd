class_name BorderSnap
extends RefCounted
## UF-7: borders that share a line with no gap. Pure functions on the document; the tools (DrawCurveTool, ShapeHandles) and FixActions call them.
##   find          the neighbour's vertex, else edge, near a point (what a drawn or dragged point snaps to)
##   trace         the neighbour's points between two snaps, the short way round (a shared border of hundreds of points takes two clicks)
##   coincident    the neighbours' points at the same place as a point (they move together)
##   weld_cmds     makes borders really share what they touch: a point near a neighbour's point lands exactly on it, a point on a neighbour's edge is inserted
##                 into that edge too (a point merely lying on a straight edge rounds to a 1 cm sliver), and the same the other way round
##   close_gaps    existing borders: this border's points within a distance go onto the neighbour
##   trim          this border cut back at the neighbour where they overlap (UF-6's fix)
## Builder side: shared points and edges are no overlap (region_place.overlap_area), the engine tests each province's own polygon.

const EPS := 0.02  ## m: closer than this counts as the same place (project points are stored to 0.001 m in frames of their own)
const CLOSE_DEFAULT := 32.0  ## m: Close gaps reaches this far


## Local point for an exact world place (ShapeHandles.local_point rounds to 0.01 m, which would leave a sliver).
static func local_exact(doc: Document, id: String, w: Vector2, like):
	var xf: Array = doc.world_xf(id)
	var l := Document.rot(w - xf[0], -xf[1])
	l = Vector2(snappedf(l.x, 0.0001), snappedf(l.y, 0.0001))
	if like is Vector3:
		return Vector3(l.x, like.y, l.y)
	if like is Array and like.size() == 3:
		return [l.x, like[1], l.y]
	return [l.x, l.y]


## The nearest neighbour's vertex within `radius` m of w, else the nearest point on an edge: {w, id, vertex, edge, t} (vertex -1 on an edge), {} = none.
static func find(doc: Document, w: Vector2, radius: float, exclude: Array = [], only: String = "") -> Dictionary:
	var o := BorderOverlap.of(doc)
	o.update()
	var best := {}
	var best_d := radius
	for id: String in o.loops:
		if exclude.has(id) or (only != "" and id != only) or not (o.boxes[id] as Rect2).grow(radius).has_point(w):
			continue
		var pts: PackedVector2Array = o.loops[id]
		for i in pts.size():
			var d := w.distance_to(pts[i])
			if d <= best_d:
				best_d = d
				best = {"w": pts[i], "id": id, "vertex": i, "edge": -1, "t": 0.0}
	if not best.is_empty():
		return best
	best_d = radius
	for id: String in o.loops:
		if exclude.has(id) or (only != "" and id != only) or not (o.boxes[id] as Rect2).grow(radius).has_point(w):
			continue
		var pts: PackedVector2Array = o.loops[id]
		for i in pts.size():
			var a := pts[i]
			var b := pts[(i + 1) % pts.size()]
			var q := Geometry2D.get_closest_point_to_segment(w, a, b)
			var d := w.distance_to(q)
			if d <= best_d:
				best_d = d
				best = {"w": q, "id": id, "vertex": -1, "edge": i, "t": a.distance_to(q) / maxf(a.distance_to(b), 0.0001)}
	return best


static func _pos(hit: Dictionary) -> float:
	return float(hit["vertex"]) if int(hit["vertex"]) >= 0 else float(hit["edge"]) + float(hit["t"])


## The way from a snap to the next one when several borders meet at a corner: both as places on one loop ([from, to], [] = they share none).
static func on_one_loop(doc: Document, from: Dictionary, to: Dictionary) -> Array:
	if from["id"] == to["id"]:
		return [from, to]
	var a := find(doc, from["w"], EPS, [], to["id"])
	if not a.is_empty():
		return [a, to]
	var b := find(doc, to["w"], EPS, [], from["id"])
	return [from, b] if not b.is_empty() else []


## The neighbour's points strictly between two snaps on one loop, the shorter way round (`long_way`: the other one). Both snaps on the same loop.
static func trace(pts: PackedVector2Array, a: Dictionary, b: Dictionary, long_way: bool = false) -> PackedVector2Array:
	var n := pts.size()
	var pa := _pos(a)
	var pb := _pos(b)
	var fwd := PackedVector2Array()
	var i := (floori(pa) + 1) % n
	var guard := 0
	while guard < n and not _reached(i, pa, pb, n):
		fwd.append(pts[i])
		i = (i + 1) % n
		guard += 1
	var back := PackedVector2Array()
	i = (ceili(pa) - 1 + n) % n
	guard = 0
	while guard < n and not _reached(n - 1 - i, n - 1 - pa, n - 1 - pb, n):
		back.append(pts[i])
		i = (i - 1 + n) % n
		guard += 1
	var wa: Vector2 = a["w"]
	var wb: Vector2 = b["w"]
	var short_fwd := _length(wa, fwd, wb) <= _length(wa, back, wb)
	return fwd if short_fwd != long_way else back


## Walking up from pa, is index i at or past pb?
static func _reached(i: int, pa: float, pb: float, n: int) -> bool:
	return fposmod(float(i) - pa, float(n)) >= fposmod(pb - pa, float(n))


static func _length(a: Vector2, mid: PackedVector2Array, b: Vector2) -> float:
	var s := 0.0
	var p := a
	for q: Vector2 in mid:
		s += p.distance_to(q)
		p = q
	return s + p.distance_to(b)


## [[other id, vertex index]]: the neighbours' points at world place w.
static func coincident(doc: Document, id: String, w: Vector2) -> Array:
	var o := BorderOverlap.of(doc)
	o.update()
	var out: Array = []
	for other: String in o.loops:
		if other == id or not (o.boxes[other] as Rect2).grow(EPS).has_point(w):
			continue
		var pts: PackedVector2Array = o.loops[other]
		for i in pts.size():
			if pts[i].distance_to(w) <= EPS:
				out.append([other, i])
	return out


## Commands that make `id` share exactly what it touches. `touched`: only these of its points (a drag's point; [] = all).
static func weld_cmds(doc: Document, id: String, touched: Array = []) -> Array:
	var o := BorderOverlap.of(doc)
	o.update()
	if not o.loops.has(id):
		return []
	var mine: Array = (doc.get_entity(id).props["points"] as Array).duplicate(true)
	var world: PackedVector2Array = o.loops[id]
	var box := (o.boxes[id] as Rect2).grow(EPS)
	var changed := false
	var inserts := {}  # other id -> [[edge, t, world place]]
	for i in world.size():
		if not touched.is_empty() and not touched.has(i):
			continue
		var w := world[i]
		var hit := find(doc, w, EPS, [id])
		if hit.is_empty():
			continue
		if int(hit["vertex"]) >= 0:
			if w != hit["w"]:
				mine[i] = local_exact(doc, id, hit["w"], mine[i])
				world[i] = hit["w"]
				changed = true
		else:
			if not inserts.has(hit["id"]):
				inserts[hit["id"]] = []
			(inserts[hit["id"]] as Array).append([int(hit["edge"]), float(hit["t"]), w])
	var cmds: Array = []
	for other: String in inserts:
		var pts: Array = (doc.get_entity(other).props["points"] as Array).duplicate(true)
		var rows: Array = inserts[other]
		rows.sort_custom(func(a: Array, b: Array) -> bool: return a[0] > b[0] or (a[0] == b[0] and a[1] > b[1]))  # from the back: indices stay right
		for r: Array in rows:
			pts.insert(int(r[0]) + 1, local_exact(doc, other, r[2], pts[int(r[0])]))
		cmds.append(Commands.SetProperty.new(other, "points", pts, false))
	# the other way round: a neighbour's point lying on one of my edges (only the edges at a touched point)
	var extra: Array = []
	for other: String in o.loops:
		if other == id or not (o.boxes[other] as Rect2).intersects(box):
			continue
		for q: Vector2 in o.loops[other]:
			if not box.has_point(q):
				continue
			for i in world.size():
				var j := (i + 1) % world.size()
				if not touched.is_empty() and not (touched.has(i) or touched.has(j)):
					continue
				var a := world[i]
				var b := world[j]
				if a.distance_to(q) <= EPS or b.distance_to(q) <= EPS or Geometry2D.get_closest_point_to_segment(q, a, b).distance_to(q) > EPS:
					continue
				extra.append([i, a.distance_to(q), q])
				break
	extra.sort_custom(func(a: Array, b: Array) -> bool: return a[0] > b[0] or (a[0] == b[0] and a[1] > b[1]))
	var last := Vector2.INF
	for r: Array in extra:
		if (r[2] as Vector2).distance_to(last) > EPS:  # a place two neighbours share goes in once
			mine.insert(int(r[0]) + 1, local_exact(doc, id, r[2], mine[int(r[0])]))
			changed = true
		last = r[2]
	if changed:
		cmds.append(Commands.SetProperty.new(id, "points", mine, false))
	return cmds


## Moves this border's points within `radius` m onto its neighbours, following a neighbour's points between two that landed on it. One undo step.
## Returns how many points moved (0 = nothing near).
static func close_gaps(doc: Document, id: String, radius: float = CLOSE_DEFAULT) -> int:
	var o := BorderOverlap.of(doc)
	o.update()
	if not o.loops.has(id):
		return 0
	var src: PackedVector2Array = o.loops[id]
	var like = (doc.get_entity(id).props["points"] as Array)[0]
	var out := PackedVector2Array()
	var prev := {}
	var moved := 0
	for w: Vector2 in src:
		var hit := find(doc, w, radius, [id])
		if not hit.is_empty() and not prev.is_empty() and hit["id"] == prev["id"]:
			out.append_array(trace(o.loops[hit["id"]], prev, hit))
		var at: Vector2 = hit["w"] if not hit.is_empty() else w
		if out.is_empty() or out[out.size() - 1].distance_to(at) > EPS:
			out.append(at)
		if not hit.is_empty() and w.distance_to(at) > EPS:
			moved += 1
		prev = hit
	if moved == 0 or out.size() < 3:
		return 0
	if out[0].distance_to(out[out.size() - 1]) <= EPS:
		out.remove_at(out.size() - 1)
	var pts: Array = []
	for w: Vector2 in out:
		pts.append(local_exact(doc, id, w, like))
	doc.begin_interaction("Close gaps to neighbours")
	doc.set_property(id, "points", pts, false)
	for c: Command in weld_cmds(doc, id):
		doc.execute(c)
	doc.end_interaction()
	return moved


## The border cut back at everything it overlaps: PackedVector2Array of the one shape left, or a String: why not.
static func trimmed(doc: Document, id: String) -> Variant:
	var o := BorderOverlap.of(doc)
	var hits := o.hits(id)
	if hits.is_empty():
		return "This border overlaps nothing"
	var shape: PackedVector2Array = o.loops[id]
	for h: Dictionary in hits:
		var parts: Array = Geometry2D.clip_polygons(shape, o.loops[h["other"]]).filter(func(p: PackedVector2Array) -> bool: return not Geometry2D.is_polygon_clockwise(p))
		if parts.size() != 1:
			return "Cutting at %s would leave %s: move its points by hand" % [doc.display_name(h["other"]), "nothing" if parts.is_empty() else "several pieces"]
		shape = parts[0]
	return shape


## Applies trimmed(); true when the border changed. One undo step.
static func trim(doc: Document, id: String) -> bool:
	var shape = trimmed(doc, id)
	if not (shape is PackedVector2Array):
		return false
	var like = (doc.get_entity(id).props["points"] as Array)[0]
	var pts: Array = []
	for w: Vector2 in Placement.densify_loop(Array(shape)):
		pts.append(local_exact(doc, id, w, like))
	doc.begin_interaction("Trim border at its neighbour")
	doc.set_property(id, "points", pts, false)
	for c: Command in weld_cmds(doc, id):
		doc.execute(c)
	doc.end_interaction()
	return true
