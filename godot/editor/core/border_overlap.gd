class_name BorderOverlap
extends RefCounted
## UF-6: where borders overlap. One rule, also in the builder (tools/re/region_place.py overlap_area; parity: tests/fixtures/overlap/cases.json): an overlap is a
## place more than MIN_DEPTH metres inside both borders, so neighbours that share a border (even with 1 cm of noise on it) do not overlap. Regions against regions,
## provinces against the other provinces of their region, settlements against settlements. One instance per document (of()); it keeps the world loops and redoes
## only the pairs whose loop changed, so a point drag stays cheap on Europe's 36,754 border points. BorderSnap reads the same loops.

const MIN_DEPTH := 1.0  ## m
const RULES := {"region": "region.overlap", "province": "province.overlap", "settlement": "settlement.overlap"}
const GEOMETRY_PROPS := ["points", "pos", "origin", "yaw", "parent"]

var loops: Dictionary = {}  ## id -> PackedVector2Array, world X/Z
var boxes: Dictionary = {}  ## id -> Rect2
var _doc: WeakRef
var _pairs: Dictionary = {}  # "a|b" (a < b) -> [PackedVector2Array], the overlap's pieces; no key = not computed; [] = none
var _stale := true


static func of(doc: Document) -> BorderOverlap:
	if doc.has_meta("border_overlap"):
		return doc.get_meta("border_overlap")
	var o := BorderOverlap.new()
	o._doc = weakref(doc)
	doc.set_meta("border_overlap", o)
	doc.bus.entity_changed.connect(func(_id: String, props: Array) -> void:
		if props.is_empty() or props.any(func(p) -> bool: return str(p) in GEOMETRY_PROPS):
			o._stale = true)
	doc.bus.entity_added.connect(func(_id: String) -> void: o._stale = true)
	doc.bus.entity_removed.connect(func(_id: String) -> void: o._stale = true)
	doc.bus.bulk_ended.connect(func() -> void: o._stale = true)
	return o


## The overlap of two world loops: its pieces more than MIN_DEPTH inside both ([] = none, they only touch).
static func pieces(a: PackedVector2Array, b: PackedVector2Array) -> Array:
	var out: Array = []
	if a.size() < 3 or b.size() < 3 or not box_of(a).grow(1.0).intersects(box_of(b)):
		return out
	for p: PackedVector2Array in Geometry2D.intersect_polygons(a, b):
		if not Geometry2D.is_polygon_clockwise(p) and not Geometry2D.offset_polygon(p, -MIN_DEPTH).is_empty():
			out.append(p)
	return out


static func box_of(pts: PackedVector2Array) -> Rect2:
	var lo := pts[0]
	var hi := pts[0]
	for q: Vector2 in pts:
		lo = Vector2(minf(lo.x, q.x), minf(lo.y, q.y))
		hi = Vector2(maxf(hi.x, q.x), maxf(hi.y, q.y))
	return Rect2(lo, hi - lo)


static func centre_of(p: PackedVector2Array) -> Vector2:
	var s := Vector2.ZERO
	for q: Vector2 in p:
		s += q
	return s / float(maxi(p.size(), 1))


## Brings loops and pairs up to date with the document (cheap when nothing changed).
func update() -> void:
	if not _stale:
		return
	_stale = false
	var doc: Document = _doc.get_ref()
	if doc == null:
		return
	var seen := {}
	var changed: Array = []
	for kind: String in RULES:
		for id: String in doc.ids_of_kind(kind):
			if not Curves.is_polygon(doc, id):
				continue
			seen[id] = true
			var pts := Curves.world_points(doc, id)
			if not loops.has(id) or loops[id] != pts:
				loops[id] = pts
				boxes[id] = box_of(pts)
				changed.append(id)
	for id: String in loops.keys():
		if not seen.has(id):
			loops.erase(id)
			boxes.erase(id)
			changed.append(id)
	for id: String in changed:
		for k: String in _pairs.keys():
			if k.get_slice("|", 0) == id or k.get_slice("|", 1) == id:
				_pairs.erase(k)
	for kind: String in RULES:
		var ids: Array = doc.ids_of_kind(kind).filter(func(i: String) -> bool: return loops.has(i))
		for a: String in changed:
			if not loops.has(a) or doc.get_entity(a).kind != kind:
				continue
			for b: String in ids:
				if a != b and not _pairs.has(_key(a, b)):
					_pairs[_key(a, b)] = pieces(loops[a], loops[b])


static func _key(a: String, b: String) -> String:
	return "%s|%s" % [a, b] if a < b else "%s|%s" % [b, a]


## Provinces only count against the provinces of the same region (the build's rule).
func _counts(doc: Document, a: String, b: String) -> bool:
	return doc.get_entity(a).kind != "province" or doc.get_entity(a).parent == doc.get_entity(b).parent


## [{other, pieces}] of one border.
func hits(id: String) -> Array:
	update()
	var out: Array = []
	var doc: Document = _doc.get_ref()
	for k: String in _pairs:
		if (_pairs[k] as Array).is_empty():
			continue
		var a := k.get_slice("|", 0)
		var b := k.get_slice("|", 1)
		if (a == id or b == id) and doc.has_entity(a) and doc.has_entity(b) and _counts(doc, a, b):
			out.append({"other": b if a == id else a, "pieces": _pairs[k]})
	return out


## Every overlap piece now, for the map: [{a, b, poly, centre}].
func all_pieces() -> Array:
	update()
	var out: Array = []
	var doc: Document = _doc.get_ref()
	for k: String in _pairs:
		var a := k.get_slice("|", 0)
		var b := k.get_slice("|", 1)
		if (_pairs[k] as Array).is_empty() or not doc.has_entity(a) or not doc.has_entity(b) or not _counts(doc, a, b):
			continue
		for p: PackedVector2Array in _pairs[k]:
			out.append({"a": a, "b": b, "poly": p, "centre": centre_of(p)})
	return out


## Registers the rules with a validator (main.gd, beside SchemaRules.register_all).
static func register_all(v: Validator) -> void:
	for kind: String in RULES:
		v.register(rule(kind))


## The validator's rule of a kind: same id as the builder's (error: the build refuses an overlap; §4a parity fixture). The map's hatching reads the same pairs.
static func rule(kind: String) -> Dictionary:
	var word := {"region": "Region borders", "province": "Province borders", "settlement": "Settlement borders"}[kind] as String
	return {"id": RULES[kind], "severity": "error", "field": "points", "kinds": [kind], "origin": "schema", "fixes": ["edit.trim_border_overlap"],
		"text": "%s must not overlap: in the game the one entered first stays current until the player leaves it." % word,
		"check": func(doc: Document, id: String):
			var h: Array = of(doc).hits(id)
			if h.is_empty():
				return false
			var names := PackedStringArray(h.map(func(x: Dictionary) -> String: return doc.display_name(x["other"])))
			return {"text": "Overlaps %s (hatched on the map): in the game the one entered first stays current until the player leaves it." % ", ".join(names),
				"pos": centre_of((h[0]["pieces"] as Array)[0])}}
