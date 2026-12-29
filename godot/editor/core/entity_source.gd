class_name EntitySource
extends PropertySource
## PropertySource over one Document entity (holds the id, never the Entity).

var doc: Document
var id: String


func _init(p_doc: Document, p_id: String) -> void:
	doc = p_doc
	id = p_id


func title() -> String:
	var e := doc.get_entity(id)
	return "%s: %s" % [Schemas.kind_label(Schemas.kind_of(e)) if e else "?", doc.display_name(id)]


func schema() -> Array:
	var e := doc.get_entity(id)
	return Schemas.props_of(Schemas.kind_of(e)) if e else []


## Absent.instance for an optional property that is not in the file.
func get_value(name: String):
	var e := doc.get_entity(id)
	if e == null:
		return null
	match name:
		"id":
			return e.id
		"kind":
			return e.props.get("kind", e.kind)
		"parent":
			return e.parent
	var v = doc.get_prop(id, name)
	if not (v is Absent):
		return v
	var def := Schemas.prop_def(Schemas.kind_of(e), name)
	if def.get("optional", false):
		return v
	return Schemas.value_when_unset(schema(), get_value, def)


func set_value(name: String, value) -> Command:
	var e := doc.get_entity(id)
	if e == null or name == "id" or (name == "kind"):
		return null
	if name == "parent":
		return Commands.SetParent.new(id, value)
	if name == "pos":  # a move: kinds with a MoveRule (edit entities) add their own commands
		var cmds := MoveRules.commands_for(doc, id, value)
		if cmds.size() > 1:
			return Commands.Batch.new(cmds, "Move %s" % doc.display_name(id), doc.scope_of(id))
		return cmds[0]
	return Commands.SetProperty.new(id, name, value)


func scope() -> String:
	return doc.scope_of(id)


## Entities this entity may be re-parented to (same layer, not itself or below it).
func parent_candidates() -> Array:
	var out: Array = []
	var layer := doc.layer_of(id)
	var below := doc.descendants_of(id)
	for other: String in doc.entities:
		if other != id and not (other in below) and doc.layer_of(other) == layer:
			out.append(other)
	return out
