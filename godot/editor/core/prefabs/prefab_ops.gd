class_name PrefabOps
extends RefCounted
## Calls tools/editor/prefab.py (the ONE implementation of prefabs: saving a selection, expanding an instance, versions, overrides, sharing)
## and turns its answers into entities. No prefab logic lives here: only the process call and the conversion of records to commands.

static var script_override := ""  ## tests point it at another script


## The in-game place tool's hook (GamePlace._default_prefab_place finds this static method by class name): a copy of the prefab `id` (a library
## id: project, My library or built-in) at the world point `pos` turned `yaw`, one undo step. Returns the new copy's id, "" = failed.
static func place(id: String, pos: Vector3, yaw: float) -> String:
	return PrefabService.current.place_by_id(id, pos, yaw) if PrefabService.current != null else ""


## Many copies at once, ONE undo step (the in-game scatter brush): items = [{"pos": [x, y, z], "yaw": deg}] in world metres. Returns the new ids.
static func place_many(id: String, items: Array) -> Array:
	return PrefabService.current.place_many_by_id(id, items) if PrefabService.current != null else []


static func script_path() -> String:
	if script_override != "":
		return script_override
	return ProjectSettings.globalize_path("res://").path_join("../../tools/editor/prefab.py").simplify_path()


## Runs one prefab.py command with --json; the answer ({"ok": true, ...} or {"ok": false, "error"}).
static func run(args: Array) -> Dictionary:
	var out: Array = []
	var a: Array = ["-X", "utf8", script_path()]
	a.append_array(args)
	a.append("--json")
	var code := OS.execute(Paths.python(), PackedStringArray(a), out, true)
	var text := str(out[0]).strip_edges() if not out.is_empty() else ""
	var line := text.get_slice("\n", text.get_slice_count("\n") - 1).strip_edges() if text != "" else ""
	var d: Variant = JSON.parse_string(line) if line.begins_with("{") else null
	if d is Dictionary:
		return d
	return {"ok": false, "error": "The prefab tool did not answer (exit %d): %s" % [code, text.right(300)]}


## Writes the document's entities as {layer id: [entities.json records]} (prefab.py --entities) and returns the file's OS path.
static func entities_file(doc: Document) -> String:
	DirAccess.make_dir_recursive_absolute("user://prefab_ops")
	var all := {}
	for lid: String in doc.ids_of_kind("layer"):
		all[lid] = JC3ProjLoader.layer_entities(doc, lid)
	var path := ProjectSettings.globalize_path("user://prefab_ops/entities.json")
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(JsonOut.dumps(all))
	f.close()
	return path


## An entities.json record (what prefab.py returns) as an AddEntity command.
static func add_command(rec: Dictionary) -> Commands.AddEntity:
	var e := JC3ProjLoader.entity_from_json(rec)
	var cmd := Commands.AddEntity.new(e.kind, e.parent, e.props, e.id)
	cmd.snap["extra"] = e.extra.duplicate(true)
	return cmd


static func snapshot_of(rec: Dictionary) -> Dictionary:
	return JC3ProjLoader.entity_from_json(rec).snapshot()


## One sync report entry (prefab.py sync: {added, removed, changed, version, uid}) as the Apply command of the instance.
static func apply_command(inst: String, rep: Dictionary) -> PrefabCommands.Apply:
	var add: Array = []
	for r: Dictionary in rep.get("added", []):
		add.append(snapshot_of(r))
	var chg: Array = []
	for r: Dictionary in rep.get("changed", []):
		chg.append(snapshot_of(r))
	return PrefabCommands.Apply.new(inst, rep.get("removed", []), add, chg, int(rep.get("version", 1)), str(rep.get("uid", "")))


static func is_instance(doc: Document, id: String) -> bool:
	var e: Entity = doc.get_entity(id)
	return e != null and e.kind == "prefab" and not e.extra.has("prefab_local")


## The top instance a part belongs to ("" when `id` is not part of one).
static func instance_of(doc: Document, id: String) -> String:
	var cur: Entity = doc.get_entity(id)
	if cur == null or not cur.extra.has("prefab_local"):
		return ""
	var guard := 0
	while cur != null and cur.extra.has("prefab_local") and guard < 64:
		cur = doc.get_entity(cur.parent)
		guard += 1
	return cur.id if cur != null and cur.kind == "prefab" else ""


## Every top instance of the document.
static func instances(doc: Document) -> Array:
	var out: Array = []
	for id: String in doc.ids_of_kind("prefab"):
		if is_instance(doc, id):
			out.append(id)
	return out
