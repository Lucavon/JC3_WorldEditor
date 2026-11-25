class_name NestedSource
extends PropertySource
## UI-5: a document source over the fields of ONE dictionary property of an entity (a scatter set's `scatter`: models, density,
## spacing ...), described by its own defs. An edit is one SetProperty of the whole dictionary (one undo step in the entity's scope,
## named after the field); fields not in the file read as their defaults. The Tool panel labels it "island data · undo".

var doc: Document
var id: String
var prop: String
var defs: Array = []
var defaults: Dictionary = {}
var label := ""


func _init(p_doc: Document, p_id: String, p_prop: String, p_defs: Array, p_defaults: Dictionary, p_label: String) -> void:
	doc = p_doc
	id = p_id
	prop = p_prop
	defs = p_defs
	defaults = p_defaults
	label = p_label


func title() -> String:
	return "%s: %s" % [label, doc.display_name(id)] if doc.has_entity(id) else label


func schema() -> Array:
	return defs


func _dict() -> Dictionary:
	var v = doc.get_prop(id, prop) if doc.has_entity(id) else {}
	return v if v is Dictionary else {}


func get_value(name: String):
	return _dict().get(name, defaults.get(name))


func set_value(name: String, value) -> Command:
	if not doc.has_entity(id):
		return null
	var d := _dict().duplicate(true)
	d[name] = value
	var cmd := Commands.SetProperty.new(id, prop, d)
	var label_of := name
	for def: Dictionary in defs:
		if def["name"] == name:
			label_of = Schemas.label_of(def).to_lower()
	cmd.label = "Set %s %s" % [label.to_lower(), label_of]
	return cmd


func scope() -> String:
	return doc.scope_of(id)
