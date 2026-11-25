class_name SchemaRules
extends RefCounted
## R3-a: the declarative validation rules of the schema (tools/editor/schema), read here and by the builder (tools/editor/jc3proj.py
## rule_issues: the same keys, the same rule ids; parity fixtures in tests/fixtures/validation). Every one is an error: the builder
## enforces them. Keys of a prop def (a number / pattern, or {value, text} with an own text):
##   required: true      the value in effect (stored, else the def's default) is not empty   rule <kind>.<prop>.required
##   min_items: n        a list with at least n items (an empty list: `required`)  rule <kind>.<prop>.min_items
##   max_spacing: m      list points (x, z) at most m apart; `loop: true` closes it  rule <kind>.<prop>.max_spacing (point = the later one)
##   item_pattern: re    every item of a string list matches                       rule <kind>.<prop>.item_pattern
##   no_self_cross: true a closed outline whose edges cross (or with no area)      rule <kind>.<prop>.no_self_cross (R3-f)
## R3-c, from a kind's `transform` / `stored_yaw` (a stored value of a part the kind does not show is a problem, never a row):
##   transform.heading_applied  info   a heading on a border / line kind: the build turns the points by it (fix: bake it)
##   transform.heading_ignored  info   a heading the build never reads (fix: reset it)
##   transform.tilt_refused     error  tilt / roll on a kind without them: the builder refuses a tilted frame (fix: reset it)
## A kind's `rules` list: {id, severity, field, text, fixes, when}; `when` holds all of these that it names:
##   parent_kind_is_not: kind      the parent entity is not of that kind (a layer parent counts as not)
##   prop_empty: name | [names]    each named prop is unset, null, "" or []
##   ref_not_kind: {prop: kind}    the prop does not name an entity of that kind (empty included)
##   layer_prop_is_not: {path: v}  the entity's layer has another value there (unset = the layer def's default)

const KEYS := ["required", "min_items", "max_spacing", "item_pattern", "no_self_cross"]


## Registers every schema rule of the loaded Schemas with the validator (call again after Schemas change: the ids are replaced).
static func register_all(v: Validator) -> void:
	for kind: String in Schemas.kinds():
		if kind == "layer" or kind.begins_with("layer:"):
			continue
		for d: Dictionary in Schemas.props_of(kind):
			for key: String in KEYS:
				if d.has(key):
					v.register(prop_rule(kind, d, key))
			if d.get("type") in ["int", "float"] and (d.has("min") or d.has("max") or d.has("hard_min") or d.has("hard_max")):
				v.register(limit_rule(kind, d))
		for r: Dictionary in Schemas.kinds()[kind].get("rules", []):
			v.register(kind_rule(kind, r))
	for r: Dictionary in transform_rules():
		v.register(r)


static func transform_rules() -> Array:
	var applied: Array = []
	var ignored: Array = []
	var flat: Array = []
	for kind: String in Schemas.kinds():
		if kind == "layer" or kind.begins_with("layer:") or not Schemas.kinds()[kind].has("transform"):
			continue
		var t := Schemas.transform_of(kind)
		if not t.has("yaw"):
			(applied if str(Schemas.kinds()[kind].get("stored_yaw", "ignored")) == "applied" else ignored).append(kind)
		if not t.has("tilt"):
			flat.append(kind)
	var yaw_of := func(e: Entity) -> float: return float(e.props.get("yaw", 0.0)) if (e.props.get("yaw", 0.0) is float or e.props.get("yaw", 0.0) is int) else 0.0
	return [
		{"id": "transform.heading_applied", "severity": "info", "kinds": applied, "fixes": ["transform.bake_heading"], "origin": "schema",
			"text": "This border is turned by a stored heading: the build turns its points by it. Bake it into the points (the shape stays).",
			"check": func(doc: Document, id: String):
				var y: float = yaw_of.call(doc.get_entity(id))
				return {} if absf(y) < 1e-6 else {"text": "This border is turned by %s° (a stored heading): the build turns its points by it. Bake it into the points; the shape stays." % str(snappedf(y, 0.01))}},
		{"id": "transform.heading_ignored", "severity": "info", "kinds": ignored, "fixes": ["transform.reset_ignored"], "origin": "schema",
			"text": "A stored heading the build ignores for this kind.",
			"check": func(doc: Document, id: String):
				var e: Entity = doc.get_entity(id)
				var y: float = yaw_of.call(e)
				return {} if absf(y) < 1e-6 else {"text": "Heading %s° is ignored for %s: reset it." % [str(snappedf(y, 0.01)), Schemas.short_label(e.kind).to_lower()]}},
		{"id": "transform.tilt_refused", "severity": "error", "kinds": flat, "fixes": ["transform.reset_ignored"], "origin": "schema",
			"text": "A tilted frame (tilt / roll): the build refuses it for this kind. Reset tilt and roll.",
			"check": func(doc: Document, id: String):
				var e: Entity = doc.get_entity(id)
				for k: String in ["tilt", "roll"]:
					var v = e.props.get(k, 0.0)
					if (v is float or v is int) and absf(float(v)) > 1e-6:
						return true
				return false},
	]


static func _spec(raw) -> Dictionary:
	return raw if raw is Dictionary else {"value": raw}


static func prop_rule(kind: String, d: Dictionary, key: String) -> Dictionary:
	var spec := _spec(d[key])
	var name: String = d["name"]
	var label := Schemas.label_of(d)
	var check := Callable()
	var text := str(spec.get("text", ""))
	match key:
		"required":
			var dflt = d.get("default")
			check = func(doc: Document, id: String):
				var v = value_of(doc.get_entity(id), name)
				return is_empty(dflt if v == null else v)
			if text == "":
				text = "%s is empty: the build needs it." % label
		"min_items":
			var n := int(spec["value"])
			check = func(doc: Document, id: String):
				var l = value_of(doc.get_entity(id), name)
				return l is Array and not (l as Array).is_empty() and (l as Array).size() < n
			if text == "":
				text = "%s needs at least %d %s." % [label, n, "points" if str(d.get("item_type", "")).begins_with("vec") else "items"]
		"max_spacing":
			var m := float(spec["value"])
			var loop := bool(d.get("loop", false))
			check = func(doc: Document, id: String):
				var i := first_gap(value_of(doc.get_entity(id), name), m, loop)
				return {} if i < 0 else {"point": i}
			if text == "":
				text = "%s: two points are more than %s m apart: add a point between them." % [label, str(m)]
		"no_self_cross":
			check = func(doc: Document, id: String):
				var l = value_of(doc.get_entity(id), name)
				return l is Array and (l as Array).size() >= 3 and crosses_itself(l)
			if text == "":
				text = "%s crosses itself: move a corner so the edges do not cross." % label
		"item_pattern":
			var re := RegEx.create_from_string(str(spec["value"]))
			var own := text != ""
			if not own:
				text = "%s: every entry must be an object id like 0A1B2C3D:1 (hex : decimal)." % label
			check = func(doc: Document, id: String):
				var l = value_of(doc.get_entity(id), name)
				if not (l is Array):
					return false
				for i in (l as Array).size():
					if re.search(str(l[i])) == null:
						return {"point": i} if own else {"point": i, "text": "%s: '%s' is not an object id like 0A1B2C3D:1 (hex : decimal)." % [label, str(l[i])]}
				return false
	return {"id": "%s.%s.%s" % [kind, name, key], "severity": "error", "text": text, "field": name, "kinds": [kind], "check": check,
		"fixes": spec.get("fixes", []), "origin": "schema"}


## UF-1: a number past its usual range is applied and marked, never refused (NumberLimits). Only the editor judges it, so at most a warning (never blocks).
static func limit_rule(kind: String, d: Dictionary) -> Dictionary:
	var name: String = d["name"]
	var label := Schemas.label_of(d)
	var check := func(doc: Document, id: String):
		var v = value_of(doc.get_entity(id), name)
		if not (v is float or v is int):
			return false
		var n := NumberLimits.note(d, float(v))
		return false if n["level"] == "" else {"text": "%s: %s" % [label, str(n["text"])]}
	return {"id": "%s.%s.past_limit" % [kind, name], "severity": "warning", "text": "%s is past its usual range." % label, "field": name, "kinds": [kind], "check": check,
		"fixes": [], "origin": "schema"}


static func kind_rule(kind: String, r: Dictionary) -> Dictionary:
	var when: Dictionary = r.get("when", {})
	var check := func(doc: Document, id: String): return holds(doc, id, when)
	return {"id": str(r["id"]), "severity": str(r.get("severity", "error")), "text": str(r.get("text", "")), "field": str(r.get("field", "")),
		"kinds": [kind], "check": check, "fixes": r.get("fixes", []), "origin": "schema"}


## Does every condition of a `when` hold for the entity?
static func holds(doc: Document, id: String, when: Dictionary) -> bool:
	var e: Entity = doc.get_entity(id)
	for k: String in when:
		match k:
			"parent_kind_is_not":
				var p: Entity = doc.get_entity(e.parent)
				if p != null and p.kind == str(when[k]):
					return false
			"prop_empty":
				for n: String in (when[k] if when[k] is Array else [when[k]]):
					if not is_empty(value_of(e, n)):
						return false
			"ref_not_kind":
				for n: String in when[k]:
					var r: Entity = doc.get_entity(str(value_of(e, n))) if value_of(e, n) is String else null
					if r != null and r.kind == str(when[k][n]):
						return false
			"layer_prop_is_not":
				var layer := doc.layer_of(id)
				for path: String in when[k]:
					var v = doc.get_prop(layer, path) if layer != "" else null
					if v == null or v is Absent:
						v = Schemas.prop_def("layer", path).get("default")
					if Schemas.same(v, when[k][path]):
						return false
			_:
				push_error("schema rule: unknown condition %s" % k)
				return false
	return true


## A prop's value as the rules see it (the parent is not a prop of the model).
static func value_of(e: Entity, name: String):
	return e.parent if name == "parent" else e.props.get(name)


static func is_empty(v) -> bool:
	return v == null or (v is String and (v as String).strip_edges() == "") or (v is Array and (v as Array).is_empty())


## The index of the first point that is more than `m` from the one before it (-1 = none); a loop also checks last -> first (index 0).
static func first_gap(l, m: float, loop: bool) -> int:
	if not (l is Array) or (l as Array).size() < 2:
		return -1
	var pts: Array = l
	for i in range(0 if loop else 1, pts.size()):
		var a: Array = pts[i - 1] if i > 0 else pts[pts.size() - 1]
		var b: Array = pts[i]
		var da := Vector2(float(a[0]), float(a[2] if a.size() > 2 else a[1]))
		var db := Vector2(float(b[0]), float(b[2] if b.size() > 2 else b[1]))
		if da.distance_to(db) > m + 1e-6:
			return i
	return -1


## A closed outline whose edges cross, or with (almost) no area (jc3proj.crosses_itself: the same tests, the same order).
static func crosses_itself(l: Array) -> bool:
	var p: Array = []
	for q in l:
		p.append(Vector2(float(q[0]), float(q[2] if (q as Array).size() > 2 else q[1])))
	var n := p.size()
	if n < 3:
		return false
	var area := 0.0
	for i in n:
		area += p[i].x * p[(i + 1) % n].y - p[(i + 1) % n].x * p[i].y
	if absf(area) < 2.0:
		return true
	return _edges_cross_brute(p) if n <= BRUTE_MAX else _edges_cross_grid(p)


const BRUTE_MAX := 64  ## outlines up to this many corners test every pair of edges; longer ones (Europe's borders: 12,000 corners) only edges that share a grid cell


## Every pair of non-neighbouring edges (the first corner's edge and the last one are neighbours as well).
static func _edges_cross_brute(p: Array) -> bool:
	var n := p.size()
	for i in n:
		for j in range(i + 1, n):
			if j == i + 1 or (i == 0 and j == n - 1):
				continue
			if _hit(p[i], p[(i + 1) % n], p[j], p[(j + 1) % n]):
				return true
	return false


## The same answer as _edges_cross_brute (two edges cross only where their boxes overlap, so only edges that share a grid cell are tested), in about
## linear time: a 12,000-corner border took 13 s with every pair and takes a fraction of a second. The cells are twice the mean edge length.
static func _edges_cross_grid(p: Array) -> bool:
	var n := p.size()
	var total := 0.0
	for i in n:
		total += (p[i] as Vector2).distance_to(p[(i + 1) % n])
	var cs := maxf(2.0 * total / float(n), 1.0)
	var cells := {}
	for i in n:
		var a: Vector2 = p[i]
		var b: Vector2 = p[(i + 1) % n]
		var x0 := floori(minf(a.x, b.x) / cs)
		var x1 := floori(maxf(a.x, b.x) / cs)
		var z0 := floori(minf(a.y, b.y) / cs)
		var z1 := floori(maxf(a.y, b.y) / cs)
		for cz in range(z0, z1 + 1):
			for cx in range(x0, x1 + 1):
				var k := Vector2i(cx, cz)
				if cells.has(k):
					(cells[k] as Array).append(i)
				else:
					cells[k] = [i]
	for k: Vector2i in cells:
		var es: Array = cells[k]
		for u in es.size():
			var i: int = es[u]
			for v in range(u + 1, es.size()):
				var j: int = es[v]
				var lo := mini(i, j)
				var hi := maxi(i, j)
				if hi == lo + 1 or (lo == 0 and hi == n - 1):
					continue
				if _hit(p[lo], p[(lo + 1) % n], p[hi], p[(hi + 1) % n]):
					return true
	return false


static func _cross(a: Vector2, b: Vector2, c: Vector2) -> float:
	return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x)


static func _hit(a: Vector2, b: Vector2, c: Vector2, d: Vector2) -> bool:
	var d1 := _cross(c, d, a)
	var d2 := _cross(c, d, b)
	var d3 := _cross(a, b, c)
	var d4 := _cross(a, b, d)
	return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and d1 != 0 and d2 != 0 and d3 != 0 and d4 != 0
