class_name Junctions
extends RefCounted
## Joins between curves (C1): the `junctions` list of a road or sea lane, [{at: "start" | "end" | index, to: {road | lane: <name>, point: "start" |
## "end" | index}}] (docs: schema/kinds/road.json). Pure helpers over a Document: which entry belongs to which end of the line, where its target
## is, the nearest control point of another line to snap to, and the list edits (always the editor's exact JSON form: "start" / "end" for the
## ends, an int for the target point). No state.

const KEYS := {"road": "road", "sea_lane": "lane"}  ## kind -> the key of `to`
const SNAP_PX := 12.0


## Can this entity have junctions? (a road or sea lane)
static func supports(doc: Document, id: String) -> bool:
	var e: Entity = doc.entities.get(id)
	return e != null and KEYS.has(e.kind)


## The index of an `at` / `point` value in a line of n points (-1 = not an index of it).
static func index_of(v, n: int) -> int:
	if v is String:
		if v == "start":
			return 0
		if v == "end":
			return n - 1
		return int(v) if (v as String).is_valid_int() and int(v) < n else -1
	if v is int or v is float:
		var i := int(v)
		return i if i >= 0 and i < n else -1
	return -1


static func entries(doc: Document, id: String) -> Array:
	var e: Entity = doc.entities.get(id)
	var l = e.props.get("junctions") if e != null else null
	return l if l is Array else []


## The entity a junction joins to ("" for vanilla / other-project targets, or a name nothing has): same kind, same layer, found by name.
static func target_curve(doc: Document, id: String, j: Dictionary) -> String:
	var e: Entity = doc.entities.get(id)
	if e == null or not KEYS.has(e.kind) or not (j.get("to") is Dictionary):
		return ""
	var nm = (j["to"] as Dictionary).get(KEYS[e.kind])
	if nm == null:
		return ""
	for oid: String in doc.ids_of_kind(e.kind):
		if oid != id and doc.layer_of(oid) == doc.layer_of(id) and str(doc.get_entity(oid).props.get("name", "")) == str(nm):
			return oid
	return ""


## World X/Z of a junction's target point, or null when it is not another line of this project (vanilla, other project, missing).
static func target_world(doc: Document, id: String, j: Dictionary):
	var tid := target_curve(doc, id, j)
	if tid == "":
		return null
	var pts := Curves.world_points(doc, tid)
	var k := index_of((j["to"] as Dictionary).get("point"), pts.size())
	return pts[k] if k >= 0 else null


## The rows of OTHER lines that join line `id` (same kind and layer, by its name): [[line id, row, the point index of `id` it joins]].
static func rows_onto(doc: Document, id: String) -> Array:
	var out: Array = []
	var e: Entity = doc.entities.get(id)
	if e == null or not KEYS.has(e.kind):
		return out
	var key: String = KEYS[e.kind]
	var nm := str(e.props.get("name", ""))
	var n := (e.props.get("points", []) as Array).size()
	for oid: String in doc.ids_of_kind(e.kind):
		if oid == id:
			continue
		for j in entries(doc, oid):
			if j is Dictionary and j.get("to") is Dictionary and str((j["to"] as Dictionary).get(key, "")) == nm and doc.layer_of(oid) == doc.layer_of(id):
				var k := index_of((j["to"] as Dictionary).get("point"), n)
				if k >= 0:
					out.append([oid, j, k])
	return out


## The points of line `id` a join touches: its own rows and the other lines' onto it. {index: true}
static func joined_points(doc: Document, id: String) -> Dictionary:
	var e: Entity = doc.entities.get(id)
	var out := {}
	if e == null:
		return out
	var n := (e.props.get("points", []) as Array).size()
	for j in entries(doc, id):
		var k := index_of((j as Dictionary).get("at"), n) if j is Dictionary else -1
		if k >= 0:
			out[k] = true
	for r: Array in rows_onto(doc, id):
		out[int(r[2])] = true
	return out


## "start joins road Main street, point 3" for the Inspector list.
static func describe(doc: Document, id: String, j: Dictionary) -> String:
	var at := str(j.get("at", "?"))
	if not (j.get("to") is Dictionary):
		return "%s: (unreadable join)" % at
	var to: Dictionary = j["to"]
	var e: Entity = doc.entities.get(id)
	var key: String = KEYS.get(e.kind, "road") if e != null else "road"
	if to.has(key):
		var p = to.get("point", "?")
		return "%s joins %s %s, point %s%s" % [at, key.replace("lane", "sea lane"), to[key], p, "" if target_curve(doc, id, j) != "" else " (not found)"]
	if to.has("vanilla"):
		return "%s joins vanilla %s (%s)" % [at, str(to["vanilla"]), str(to.get("end", "?"))]
	if to.has("mod"):
		return "%s joins a road of another project (%s)" % [at, str(to.get("object", "?"))]
	return "%s: %s" % [at, JSON.stringify(to)]


## The nearest control point of ANOTHER line of the same kind and layer within `snap_px` screen pixels of world position `w`:
## {id, name, point (index), w (world X/Z)}, or {}. `to_screen(world) -> screen` is the view's projection.
static func candidate(doc: Document, id: String, w: Vector2, to_screen: Callable, snap_px: float = SNAP_PX) -> Dictionary:
	var e: Entity = doc.entities.get(id)
	if e == null or not KEYS.has(e.kind):
		return {}
	return candidate_in(doc, e.kind, doc.layer_of(id), id, w, to_screen, snap_px)


## The same for a line that does not exist yet (being drawn): its kind and layer, `exclude` = an entity not to join ("" = none).
static func candidate_in(doc: Document, kind: String, layer: String, exclude: String, w: Vector2, to_screen: Callable, snap_px: float = SNAP_PX) -> Dictionary:
	if not KEYS.has(kind):
		return {}
	var best := snap_px
	var hit := {}
	var here: Vector2 = to_screen.call(w)
	for oid: String in doc.ids_of_kind(kind):
		if oid == exclude or doc.layer_of(oid) != layer:
			continue
		var pts := Curves.world_points(doc, oid)
		for k in pts.size():
			var d := (to_screen.call(pts[k]) as Vector2).distance_to(here)
			if d <= best:
				best = d
				hit = {"id": oid, "name": str(doc.get_entity(oid).props.get("name", "")), "point": k, "w": pts[k]}
	return hit


## The list with the entry for line end `end_` ("start" | "end") set to join `to` (an existing entry for that end is replaced).
static func with_end(list: Array, end_: String, to: Dictionary, n: int) -> Array:
	var out := without_end(list, end_, n)
	out.append({"at": end_, "to": to})
	return out


## The list without the entry for line end `end_`.
static func without_end(list: Array, end_: String, n: int) -> Array:
	var i := index_of(end_, n)
	var out: Array = []
	for j in list:
		if j is Dictionary and index_of((j as Dictionary).get("at"), n) == i and i >= 0:
			continue
		out.append(j)
	return out


## The entry at list position k removed.
static func without(list: Array, k: int) -> Array:
	var out := list.duplicate()
	if k >= 0 and k < out.size():
		out.remove_at(k)
	return out


static func _is_num(v) -> bool:
	return v is int or v is float


## The edits that keep every junction pointing at the same control points after a point was INSERTED at `index` (delta +1: the points from
## there on move up) or REMOVED at `index` (delta -1: a join that pointed at it is dropped, later ones move down): [[entity id, new list]]
## for every line whose list changes (this one, by `at` indexes, and the others that join it by name, by `to.point` indexes).
## Call it AFTER the line's `points` changed (the end names are read against the new count). RL-5: an insert BEYOND an end (index 0 = a new
## first point, index n - 1 = a new last point) turns the join that sat on that end into a numbered one ("start" -> 1, "end" -> the old last
## point): it stays on the point it was on, and the new end is free (it can join something else).
static func reindex(doc: Document, id: String, index: int, delta: int) -> Array:
	var out: Array = []
	var e: Entity = doc.entities.get(id)
	if e == null or not KEYS.has(e.kind):
		return out
	var key: String = KEYS[e.kind]
	var nm := str(e.props.get("name", ""))
	var n_now: int = (e.props["points"] as Array).size() if e.props.get("points") is Array else 0
	for oid: String in doc.ids_of_kind(e.kind):
		var list := entries(doc, oid)
		var changed := false
		var nl: Array = []
		for j in list:
			if not (j is Dictionary):
				nl.append(j)
				continue
			var d: Dictionary = (j as Dictionary).duplicate(true)
			var drop := false
			if oid == id and d.has("at"):
				var a = _next(d["at"], index, delta, n_now)
				drop = a is int and a < 0
				if not drop and _differs(a, d["at"]):
					d["at"] = a
					changed = true
			var to = d.get("to")
			if not drop and to is Dictionary and str(to.get(key, "")) == nm and doc.layer_of(oid) == doc.layer_of(id) and oid != id and to.has("point"):
				var p = _next(to["point"], index, delta, n_now)
				drop = p is int and p < 0
				if not drop and _differs(p, to["point"]):
					to["point"] = p
					changed = true
			if drop:
				changed = true
			else:
				nl.append(d)
		if changed:
			out.append([oid, nl])
	return out


## Is the new reference `v` another one than the stored `old` (a JSON number may be a float: 1.0 is 1)?
static func _differs(v, old) -> bool:
	if v is int and _is_num(old):
		return v != int(old)
	return typeof(v) != typeof(old) or v != old


## The new value of a junction's point reference `v` (an index, or "start" / "end") after an insert / removal at `index` in a line that
## now has `n` points: the new index as an int (-1 = it was the removed point), or `v` itself when it needs no change ("start" / "end"
## away from an insert beyond that end, or anything that is not an index).
static func _next(v, index: int, delta: int, n: int):
	if v is String and delta > 0 and ((v == "start" and index == 0) or (v == "end" and index == n - 1)):
		v = 0 if v == "start" else n - 2  # the insert is beyond that end: the join stays on the point it was on
	if not _is_num(v):
		return v
	return _shift(int(v), index, delta)


## The new value of point index `v` after an insert / removal at `index`; -1 = it was the removed point.
static func _shift(v: int, index: int, delta: int) -> int:
	if delta > 0:
		return v + 1 if v >= index else v
	if v == index:
		return -1
	return v - 1 if v > index else v
