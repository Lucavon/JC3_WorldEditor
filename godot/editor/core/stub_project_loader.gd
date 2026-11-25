class_name StubProjectLoader
extends ProjectLoader
## Stand-in until the real project format exists: one JSON file with a flat entity list.
## If the file is missing, load_project builds a small in-memory test project (two layers, a few entities).

func default_path() -> String:
	return ProjectSettings.globalize_path("res://").path_join("stub_project.json")


func load_project(path: String) -> Document:
	if path != "" and FileAccess.file_exists(path):
		var parsed = JSON.parse_string(FileAccess.get_file_as_string(path))
		if parsed is Dictionary and parsed.get("schema") == 0:
			return _from_json(parsed)
		push_warning("stub project %s unreadable, using test project" % path)
	return make_test_project()


func save_project(doc: Document, path: String) -> Error:
	var list: Array = []
	for e: Entity in doc.entities.values():
		var props := {}
		for k in e.props:
			var def := Schemas.prop_def(e.kind, k)
			props[k] = Schemas.to_json(def.get("type", ""), e.props[k])
		list.append({"id": e.id, "kind": e.kind, "parent": e.parent, "props": props})
	var f := FileAccess.open(path, FileAccess.WRITE)
	if f == null:
		return FileAccess.get_open_error()
	f.store_string(JSON.stringify({"schema": 0, "entities": list}, "\t"))
	doc.dirty = false
	return OK


func _from_json(d: Dictionary) -> Document:
	Schemas.use_builtin()
	var doc := Document.new()
	for s: Dictionary in d["entities"]:
		var props := {}
		for k in s["props"]:
			var def := Schemas.prop_def(s["kind"], k)
			props[k] = Schemas.from_json(def.get("type", ""), s["props"][k])
		doc.load_entity(s["kind"], s["id"], s["parent"], props)
	return doc


func make_test_project() -> Document:
	Schemas.use_builtin()
	var doc := Document.new()
	doc.load_entity("layer", "ent_island", "", {"name": "Island", "origin": Vector2(-12288, 4096), "enabled": true})
	doc.load_entity("layer", "ent_main", "", {"name": "Mainland edits", "origin": Vector2(0, 0), "enabled": true})
	doc.load_entity("building", "ent_church", "ent_island", {
		"name": "Church", "style": "church", "pos": Vector3(900, 12, 1200), "yaw": 90.0, "height": 18.0,
		"floors": 2, "tint": Color("d8cfc0"), "has_lights": true, "light": "ent_lamp", "tags": ["landmark", "stone"]})
	doc.load_entity("building", "ent_house1", "ent_island", {
		"name": "House 1", "style": "house", "pos": Vector3(1000, 11, 1100), "yaw": 0.0, "height": 6.0,
		"floors": 1, "tint": Color("c0a080"), "has_lights": false, "light": "", "tags": []})
	doc.load_entity("light", "ent_lamp", "ent_island", {
		"name": "Church lamp", "pos": Vector3(910, 14, 1190), "colour": Color("ffd890"), "intensity": 800.0})
	doc.load_entity("road", "ent_road1", "ent_island", {
		"name": "Islet road", "pos": Vector2(300, 400), "width": 8.0, "lanes": 2, "speed_limit": 50.0})
	doc.load_entity("building", "ent_tower", "ent_main", {
		"name": "Water tower", "style": "tower", "pos": Vector3(-4200, 80, -2100), "yaw": 0.0, "height": 30.0,
		"floors": 1, "tint": Color("909090"), "has_lights": false, "light": "", "tags": []})
	doc.load_entity("building", "ent_warehouse", "ent_main", {
		"name": "Warehouse", "style": "warehouse", "pos": Vector3(3100, 5, 5200), "yaw": 45.0, "height": 9.0,
		"floors": 1, "tint": Color("a05040"), "has_lights": true, "light": "", "tags": ["industrial"]})
	doc.dirty = false
	return doc
