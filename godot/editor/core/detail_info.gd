class_name DetailInfo
extends RefCounted
## Which detail preset applies to an entity, from the document alone (the builder's order, tools/editor/detail.py):
## entity props "detail" (own dials) -> detail_zone containing it (highest priority, then the smallest) -> its layer's
## "detail" -> project.json "detail" -> standard. Only the preset and where it came from: dial values and guards stay in
## the builder. For the badge of the property window; what a build actually resolved is the detail map (DetailMap).

const DEFAULT := "standard"


## {"preset": name or "custom", "source": "entity" | "zone <name>" | "layer" | "project" | "default", "dials": bool}
static func at(doc: Document, id: String) -> Dictionary:
	var e := doc.get_entity(id)
	if e == null:
		return {"preset": DEFAULT, "source": "default", "dials": false}
	if e.kind != "layer" and e.props.get("detail") is Dictionary and not (e.props["detail"] as Dictionary).is_empty():
		return {"preset": "custom", "source": "entity", "dials": true}
	if e.kind != "layer" and doc.has_pos(id):
		var z := zone_at(doc, doc.world_pos(id), doc.layer_of(id))
		if z != "":
			var zp: Dictionary = doc.get_entity(z).props
			var dials: bool = zp.get("dials") is Dictionary and not (zp["dials"] as Dictionary).is_empty()
			return {"preset": str(zp.get("preset", "custom" if dials else DEFAULT)), "source": "zone " + doc.display_name(z), "dials": dials}
	var layer := id if e.kind == "layer" else doc.layer_of(id)
	if layer != "" and doc.has_entity(layer):
		var s = _spec(doc.get_entity(layer).props.get("detail"))
		if not s.is_empty():
			return s.merged({"source": "layer"})
	var p = _spec(doc.meta.get("project", {}).get("detail"))
	if not p.is_empty():
		return p.merged({"source": "project"})
	return {"preset": DEFAULT, "source": "default", "dials": false}


static func _spec(v) -> Dictionary:
	if v is String and v != "":
		return {"preset": v, "dials": false}
	if v is Dictionary and (v.has("preset") or v.has("dials")):
		var dials: bool = v.get("dials") is Dictionary and not (v["dials"] as Dictionary).is_empty()
		return {"preset": str(v.get("preset", DEFAULT)), "dials": dials}
	return {}


static func label(info: Dictionary) -> String:
	return "Detail: %s%s  (%s)" % [info["preset"], " + dials" if info["dials"] and info["preset"] != "custom" else "", info["source"]]


## The detail_zone of `layer` containing world point w: highest priority, then the smallest area; "" when none.
static func zone_at(doc: Document, w: Vector2, layer: String) -> String:
	var best := ""
	var best_pri := 0
	var best_area := 0.0
	for id: String in doc.ids_of_kind("detail_zone"):
		if doc.layer_of(id) != layer:
			continue
		var area := _contains(doc, id, w)
		if area < 0.0:
			continue
		var pri := int(doc.get_entity(id).props.get("priority", 0))
		if best == "" or pri > best_pri or (pri == best_pri and area < best_area):
			best = id
			best_pri = pri
			best_area = area
	return best


## Area of zone `id` when it contains w, else -1.
static func _contains(doc: Document, id: String, w: Vector2) -> float:
	var p: Dictionary = doc.get_entity(id).props
	var xf: Array = doc.world_xf(id)
	var local := Document.rot(w - xf[0], -xf[1])
	match str(p.get("shape", "circle")):
		"circle":
			var r := float(p.get("radius", 0.0))
			return PI * r * r if local.length() <= r else -1.0
		"box":
			var sz := Document.xz(p.get("size", [0, 0]))
			return sz.x * sz.y if absf(local.x) <= sz.x / 2 and absf(local.y) <= sz.y / 2 else -1.0
		"polygon":
			var poly := PackedVector2Array()
			for q in p.get("points", []):
				poly.append(Document.xz(q))
			if poly.size() < 3 or not Geometry2D.is_point_in_polygon(local, poly):
				return -1.0
			var a := 0.0
			for i in poly.size():
				a += poly[i - 1].cross(poly[i])
			return absf(a) / 2
	return -1.0
