class_name ProjectSource
extends PropertySource
## File > Project settings: the project.json settings described by Schemas.project_props() (common.json "project": name, frozen, build
## folder, game world index, detail preset ...). Dotted names are nested keys ("build.out"). A document source: an edit is one
## Commands.SetProjectMeta in the "project" undo scope, saved with the project.

var doc: Document


func _init(p_doc: Document) -> void:
	doc = p_doc


func title() -> String:
	return "Project"


func schema() -> Array:
	return Schemas.project_props()


## Absent for an optional setting that is not in project.json (the panel shows its default greyed).
func get_value(name: String):
	var v = Commands.SetProjectMeta.read(doc, name)
	if not (v is Absent):
		return v
	for d: Dictionary in schema():
		if d["name"] == name:
			return v if d.get("optional", false) else Schemas.default_value(d)
	return v


func set_value(name: String, value) -> Command:
	for d: Dictionary in schema():
		if d["name"] == name and d.get("readonly", false):
			return null
	var cmd := Commands.SetProjectMeta.new(name, value)
	for d: Dictionary in schema():
		if d["name"] == name:
			cmd.label = "Set project %s" % Schemas.label_of(d).to_lower()
	return cmd


func scope() -> String:
	return "project"
