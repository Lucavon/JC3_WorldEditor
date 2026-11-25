class_name Entity
extends RefCounted
## Plain data: stable id, kind, parent id ("" = world root), typed properties (schema in Schemas).

var id: String
var kind: String
var parent: String = ""
var props: Dictionary = {}
## Unknown entity-level keys of the project file, written back unchanged (format rule: keep unknown fields).
var extra: Dictionary = {}


func snapshot() -> Dictionary:
	return {"id": id, "kind": kind, "parent": parent, "props": props.duplicate(true), "extra": extra.duplicate(true)}


static func from_snapshot(s: Dictionary) -> Entity:
	var e := Entity.new()
	e.id = s["id"]
	e.kind = s["kind"]
	e.parent = s["parent"]
	e.props = (s["props"] as Dictionary).duplicate(true)
	e.extra = (s.get("extra", {}) as Dictionary).duplicate(true)
	return e
