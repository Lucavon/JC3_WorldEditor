class_name JC3ProjLoader
extends ProjectLoader
## Reads/writes docs/editor-project-format.md (schema 1): <name>.jc3proj/{project.json, layers/<dir>/{layer.json, entities.json}}.
## Values stay as parsed JSON with int/float kept apart (JsonIn; arrays/dicts of numbers); only the schema decides how a widget shows them.
## Model mapping: layer.json -> one entity of kind "layer" (props = the layer.json keys except id);
## entity -> Entity with props = name/pos/yaw/tilt/roll + the file's props{} flattened in file order; unknown
## entity-level keys go to Entity.extra. Saving writes the same canonical key order.

const SCHEMA := 1  # the project format this editor reads: jc3proj.SCHEMA (tools/editor/test_project_migrate.py checks that they agree)
const COMMON := ["name", "pos", "yaw", "tilt", "roll"]
const KNOWN := ["id", "kind", "name", "parent", "pos", "yaw", "tilt", "roll", "props"]


## {} when the project at `path` is in this editor's format. Otherwise what tools/editor/project_migrate.py says about it (UP-5):
## {state: "older" (it converts the project) | "restorable" (a newer editor converted it and kept the copies) | "newer" | "bad", schema, editor,
## why, made, by}. Python is asked only when the schema differs, so opening a current project starts no process.
static func format_status(path: String) -> Dictionary:
	var quick := format_quick(path)
	if quick.is_empty() or quick.has("why"):
		return quick
	var script := ProjectSettings.globalize_path("res://").path_join("../../tools/editor/project_migrate.py").simplify_path()
	var out := []
	OS.execute(Paths.python(), ["-X", "utf8", script, "status", path, "--json"], out, true)
	var got = JSON.parse_string(str(out[0]) if not out.is_empty() else "")
	if got is Dictionary and got.has("state"):
		return got
	return {"state": "bad", "why": "the project format could not be checked (%s)" % (str(out[0]).strip_edges().right(200) if not out.is_empty() else "no output")}


## The same without asking Python (the project list, for every project): another format is only "older" or "newer".
static func format_quick(path: String) -> Dictionary:
	var pj = _read_json(path.path_join("project.json"))
	if not pj is Dictionary or pj.get("format") != "jc3proj":
		return {"state": "bad"}
	var n := int(pj.get("schema", 0))
	if n != SCHEMA:
		return {"state": "older" if n < SCHEMA else "newer"}
	var bad := refusal(path, pj)
	return {} if bad == "" else {"state": "bad", "why": bad}


## Why a project of this format is not opened although it can be read: its project.json or a layer.json names a place outside the project or the
## build folder (ProjectPaths). "" = nothing is wrong. The entities are checked by load_project, which reads them anyway.
static func refusal(path: String, pj: Dictionary) -> String:
	var bad := ProjectPaths.problem("project", pj)
	if bad != "":
		return "project.json: " + bad
	for dir: String in pj.get("layers", []):
		var layer = _read_json(path.path_join("layers").path_join(dir).path_join("layer.json"))
		bad = ProjectPaths.problem("layer", layer) if layer is Dictionary else ""
		if bad != "":
			return "layers/%s/layer.json: %s" % [dir, bad]
	return ""


func _refuse(path: String, reason: String) -> Document:
	why = reason
	push_error("%s is not opened: %s" % [path, reason])
	return null


## The project to open: `--project=PATH` after `--` on the command line (absolute, or relative to workspace/), else hm_island.
func default_path() -> String:
	for a: String in OS.get_cmdline_user_args():
		if a.begins_with("--project="):
			var p := a.trim_prefix("--project=")
			if p.is_relative_path():
				p = ProjectSettings.globalize_path("res://").path_join("../..").path_join(p)
			return p.simplify_path()
	if DisplayServer.get_name() != "headless":  # U1: not the frozen island by default: the last project opened, else a start screen
		for r: String in RecentProjects.load_list():
			if not r.get_file().begins_with("hm_island"):
				return r
		return ""
	return ProjectSettings.globalize_path("res://").path_join("../../projects/hm_island.jc3proj").simplify_path()


func schema_path() -> String:
	return ProjectSettings.globalize_path("res://").path_join("../../tools/editor/schema").simplify_path()


## manifest.json of the project's last build (project.json build.out, relative to workspace/; default build/<name>).
func manifest_path(doc: Document) -> String:
	var pj: Dictionary = doc.meta.get("project", {})
	var out: String = pj.get("build", {}).get("out", "build/" + str(pj.get("name", "")))
	return ProjectSettings.globalize_path("res://").path_join("../..").path_join(out).path_join("manifest.json").simplify_path()


static func _read_json(path: String):
	if not FileAccess.file_exists(path):
		return null
	return JsonIn.parse(FileAccess.get_file_as_string(path))


func load_project(path: String) -> Document:
	why = ""
	var pj = _read_json(path.path_join("project.json"))
	if not (pj is Dictionary) or pj.get("format") != "jc3proj":
		push_error("not a jc3proj project: %s" % path)
		return null
	if int(pj.get("schema", 0)) != SCHEMA:  # an older or newer format: ProjectMenu.request_open offers the conversion or the kept copies first
		push_error("unsupported jc3proj schema %s (this editor reads %d)" % [str(pj.get("schema")), SCHEMA])
		return null
	var bad := refusal(path, pj)
	if bad != "":
		return _refuse(path, bad)
	if not Schemas.use_dir(schema_path()):
		return null
	var doc := Document.new()
	doc.meta = {"project": pj, "layer_dirs": {}}
	for dir: String in pj.get("layers", []):
		var ld := path.path_join("layers").path_join(dir)
		var layer = _read_json(ld.path_join("layer.json"))
		if not (layer is Dictionary):
			push_error("missing layer.json in %s" % ld)
			return null
		var lid: String = layer["id"]
		var lprops: Dictionary = layer.duplicate(true)
		lprops.erase("id")
		doc.meta["layer_dirs"][lid] = dir
		doc.load_entity("layer", lid, "", lprops)
		var ef = _read_json(ld.path_join(layer.get("entities", "entities.json")))
		if ef is Dictionary:
			for s: Dictionary in ef.get("entities", []):
				if not ProjectPaths.fits(s.get("id"), "name"):  # an id is a folder name (paint/<id>/)
					return _refuse(path, "layers/%s: entity id %s is not a plain name" % [dir, JSON.stringify(s.get("id")).left(120)])
				_load_entity(doc, s)
	doc.dirty = false
	return doc


func _load_entity(doc: Document, s: Dictionary) -> void:
	doc.insert_raw(entity_from_json(s))


## An entity of entities.json form (what the file and the builder hold) as the editor's Entity (the Earth import applies a plan this way).
static func entity_from_json(s: Dictionary) -> Entity:
	var props := {}
	for k in COMMON:
		if s.has(k):
			props[k] = s[k]
	var p: Dictionary = s.get("props", {})
	for k in p:
		props[k] = p[k]
	var extra := {}
	for k in s:
		if not (k in KNOWN):
			extra[k] = s[k]
	var e := Entity.new()
	e.id = s["id"]
	e.kind = s["kind"]
	e.parent = s.get("parent", "")
	e.props = props
	e.extra = extra
	return e


func save_project(doc: Document, path: String) -> Error:
	if not doc.meta.has("project"):
		return ERR_UNCONFIGURED
	_sync_layer_dirs(doc, path)
	why = _save_refusal(doc)
	if why != "":  # what is typed in the settings would leave a project that no longer opens
		return ERR_INVALID_DATA
	var err := _write(path.path_join("project.json"), doc.meta["project"])
	if err != OK:
		return err
	for lid: String in doc.meta["layer_dirs"]:
		if not doc.has_entity(lid):
			continue  # deleted layer: its folder is left alone (project.json still lists it; layer removal is not wired yet)
		var le: Entity = doc.get_entity(lid)
		var ld := path.path_join("layers").path_join(doc.meta["layer_dirs"][lid])
		var layer := {"id": lid}
		layer.merge(le.props)
		err = _write(ld.path_join("layer.json"), layer)
		if err != OK:
			return err
		var list := layer_entities(doc, lid)
		err = _write(ld.path_join(le.props.get("entities", "entities.json")), {"entities": list})
		if err != OK:
			return err
	err = TileStore.save_all(doc, path)  # F1a: brush tiles (sculpt deltas, paint weights) changed since the last save
	if err != OK:
		return err
	err = Sculpt3dStore.save_all(doc, path)  # S3D-E: layers/<dir>/sculpt3d/strokes.jsonl of the layers that have a 3D sculpt
	if err != OK:
		return err
	doc.dirty = false
	return OK


static func _save_refusal(doc: Document) -> String:
	var bad := ProjectPaths.problem("project", doc.meta["project"])
	if bad != "":
		return "project setting %s" % bad
	for lid: String in doc.meta["layer_dirs"]:
		if doc.has_entity(lid):
			bad = ProjectPaths.problem("layer", doc.get_entity(lid).props)
			if bad != "":
				return "layer %s: %s" % [str(doc.get_entity(lid).props.get("name", lid)), bad]
	return ""


## VE (w-objects hunk, announced): layers added in the editor (Project > Add layer > Base edits, Pick) get a folder
## (`layers/<name as identifier>`, unique against the project's dirs and the folders on disk) in meta.layer_dirs, which
## TileStore also reads; project.json `layers` is rewritten as the dirs of the layers that exist, in document order, so an
## undone add or a deleted layer never leaves a dir without a layer.json (a deleted layer's folder stays on disk).
func _sync_layer_dirs(doc: Document, path: String) -> void:
	var dirs: Dictionary = doc.meta["layer_dirs"]
	var listed: Array = []
	for lid: String in doc.ids_of_kind("layer"):
		if not dirs.has(lid):
			var base := Placement.ident(str(doc.get_entity(lid).props.get("name", "layer")))
			var d := base
			var i := 2
			while d in dirs.values() or DirAccess.dir_exists_absolute(path.path_join("layers").path_join(d)):
				d = "%s_%d" % [base, i]
				i += 1
			dirs[lid] = d
		listed.append(dirs[lid])
	doc.meta["project"]["layers"] = listed


## The entities of one layer in entities.json form (what save_project writes; the road check hands them to the builder unsaved).
static func layer_entities(doc: Document, lid: String) -> Array:
	var list: Array = []
	for e: Entity in doc.entities.values():
		if e.kind != "layer" and doc.layer_of(e.id) == lid:
			list.append(_entity_json(e))
	return list


static func entity_json(e: Entity) -> Dictionary:
	return _entity_json(e)


static func _entity_json(e: Entity) -> Dictionary:
	var d := {"id": e.id, "kind": e.kind}
	var props := {}
	for k in e.props:
		if not (k in COMMON):
			props[k] = e.props[k]
	if e.props.has("name"):
		d["name"] = e.props["name"]
	d["parent"] = e.parent
	for k in ["pos", "yaw", "tilt", "roll"]:
		if e.props.has(k):
			d[k] = e.props[k]
	d.merge(e.extra)
	d["props"] = props
	return d


static func _write(file: String, obj) -> Error:
	DirAccess.make_dir_recursive_absolute(file.get_base_dir())
	var f := FileAccess.open(file, FileAccess.WRITE)
	if f == null:
		return FileAccess.get_open_error()
	f.store_string(JsonOut.dumps(obj) + "\n")
	return OK
