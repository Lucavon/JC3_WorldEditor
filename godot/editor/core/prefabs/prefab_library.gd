class_name PrefabLibrary
extends RefCounted
## The prefab library (S3D-F, docs/editor-project-format.md "Prefabs"): built-in prefabs shipped with the editor (`res://prefabs/`), the
## project's own (`<project>/prefabs/`: also the copies its instances use) and the user's (`user://prefabs/`, "My library"). Every prefab
## is one `<id>.prefab.json`. This class only lists, finds and removes files; what a prefab means (expansion, versions, sharing) is
## tools/editor/prefab.py, called through PrefabOps.

const BUILTIN_DIR := "res://prefabs"
const USER_DIR := "user://prefabs"
const EXT := ".prefab.json"
const SOURCES := ["Project", "My library", "Built-in"]  ## priority order of a prefab found in several places

var project_dir := ""
var items: Array = []  ## one Dictionary per file: id, uid, name, category, author, version, size_m, layout, models, entries, path, source, builtin
var _thumbs: Dictionary = {}  ## path + version -> ImageTexture


func _init(p_project_dir := "") -> void:
	project_dir = p_project_dir
	reload()


func reload() -> void:
	items.clear()
	_thumbs.clear()
	for src: Array in [[project_dir.path_join("prefabs") if project_dir != "" else "", "Project", false], [USER_DIR, "My library", false],
			[BUILTIN_DIR, "Built-in", true]]:
		var d: String = src[0]
		if d == "" or not DirAccess.dir_exists_absolute(d):
			continue
		var names := DirAccess.get_files_at(d)
		names.sort()
		for f: String in names:
			if f.ends_with(EXT):
				var it := read_item(d.path_join(f))
				if not it.is_empty():
					it["source"] = src[1]
					it["builtin"] = src[2]
					items.append(it)


## The listing row of a prefab file ({} when it is not one).
static func read_item(path: String) -> Dictionary:
	var d: Variant = JsonIn.parse(FileAccess.get_file_as_string(path))
	if not (d is Dictionary) or int(d.get("format", 0)) != 1 or not (d.get("entities") is Array) or not ProjectPaths.fits(d.get("id"), "name"):  # the id is part of file names
		return {}
	var req: Dictionary = d.get("requires", {}) if d.get("requires") is Dictionary else {}
	return {"id": str(d["id"]), "uid": str(d.get("uid", "")), "name": str(d.get("name", d["id"])), "category": str(d.get("category", "My prefabs")),
		"author": str(d.get("author", "")), "version": int(d.get("version", 1)), "size_m": d.get("size_m", [10.0, 10.0]),
		"layout": d.get("layout", []), "models": req.get("models", []), "dlc": req.get("dlc", []), "entries": (d["entities"] as Array).size(), "path": path,
		"own_models": req.get("project_models", []), "own_files": req.get("files", [])}  # the models / textures that travel with it (tools/editor/prefab.py)


## What the picker shows: one row per prefab identity (uid), the highest version, the place with the highest priority on a tie.
func shown() -> Array:
	var best: Dictionary = {}
	for it: Dictionary in items:
		var key: String = str(it["uid"]) if str(it["uid"]) != "" else str(it["path"])
		if not best.has(key):
			best[key] = it
			continue
		var cur: Dictionary = best[key]
		if int(it["version"]) > int(cur["version"]) or (int(it["version"]) == int(cur["version"]) and SOURCES.find(it["source"]) < SOURCES.find(cur["source"])):
			best[key] = it
	var out: Array = best.values()
	out.sort_custom(func(a: Dictionary, b: Dictionary) -> bool:
		return str(a["category"]) < str(b["category"]) or (str(a["category"]) == str(b["category"]) and str(a["name"]).naturalnocasecmp_to(str(b["name"])) < 0))
	return out


func categories() -> Array:
	var out: Array = []
	for it: Dictionary in shown():
		if not out.has(it["category"]):
			out.append(it["category"])
	return out


func find_path(path: String) -> Dictionary:
	for it: Dictionary in items:
		if it["path"] == path:
			return it
	return {}


## The project's own copy of a prefab id ({} when the project has none).
func project_copy(id: String) -> Dictionary:
	for it: Dictionary in items:
		if it["source"] == "Project" and it["id"] == id:
			return it
	return {}


## A library file (My library / Built-in) of the same prefab (uid) with a higher version than `version`; {} when there is none.
func newer_for(uid: String, version: int) -> Dictionary:
	var best: Dictionary = {}
	for it: Dictionary in items:
		if it["source"] != "Project" and it["uid"] == uid and int(it["version"]) > version and (best.is_empty() or int(it["version"]) > int(best["version"])):
			best = it
	return best


## The folder new prefabs are saved to: the user's library, else the project's.
func save_dir(to_user: bool) -> String:
	if to_user or project_dir == "":
		return USER_DIR
	return project_dir.path_join("prefabs")


## Deletes a prefab file of the project or the user (a built-in stays). Returns false when it did not.
func delete(it: Dictionary) -> bool:
	if it.is_empty() or bool(it.get("builtin", false)):
		return false
	var ok := bool(PrefabOps.run(["remove", "--prefab", ProjectSettings.globalize_path(str(it["path"]))]).get("ok", false))  # the file and its models / textures
	reload()
	return ok


## The picker thumbnail: the layout drawn as a plan (PrefabPreview).
func thumb(it: Dictionary) -> ImageTexture:
	var key := "%s@%d" % [it["path"], int(it["version"])]
	if not _thumbs.has(key):
		_thumbs[key] = ImageTexture.create_from_image(PrefabPreview.image(it, 64))
	return _thumbs[key]
