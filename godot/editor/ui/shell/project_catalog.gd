class_name ProjectCatalog
extends RefCounted
## What the project list (ui/shell/project_list.gd) shows, as plain data: every project of the projects folder, of the folders the user added
## and of the recent list, and what the game's mod profile holds, with or without a project here. Read from disk at each call; static helpers.
##
## An entry: {path ("" = installed in the game, but no project here), name, mod (its folder name in special-mods), islands [{name, origin, cells}],
##   km (Vector2i, the islands' extent together), place ("north-west", ...), saved (unix time), state (IN_GAME | OLDER | OUT), example (bool),
##   refused (why this editor cannot read it as it is, ""), broken (bool: opening it would not help either)}

const IN_GAME := "in_game"  ## installed, and nothing was saved since
const OLDER := "older"  ## installed, but the project was saved after that
const OUT := "out"  ## not in the game
const FOLDERS_FILE := "user://project_folders.json"
const CELL := 4096.0

static var folders_file := FOLDERS_FILE  ## tests point it elsewhere


# ---------------------------------------------------------------- the folders of the list

## Folders the user added to the list, besides the projects folder (each is a folder with projects in it).
static func added_folders() -> Array:
	if not FileAccess.file_exists(folders_file):
		return []
	var v = JSON.parse_string(FileAccess.get_file_as_string(folders_file))
	return (v as Array).filter(func(p: Variant) -> bool: return p is String) if v is Array else []


## Adds a folder; a project folder itself stands for the folder it lies in. "" or why not.
static func add_folder(dir: String, projects_dir: String) -> String:
	dir = dir.simplify_path()
	if is_project(dir):
		dir = dir.get_base_dir()
	if projects_in(dir).is_empty():
		return "There is no project in %s (a project is a folder that ends in .jc3proj)" % dir
	var list := added_folders()
	for p: String in list + [projects_dir]:
		if same_path(p, dir):
			return "%s is in the list already" % dir
	list.append(dir)
	_store(list)
	return ""


static func remove_folder(dir: String) -> void:
	_store(added_folders().filter(func(p: String) -> bool: return not same_path(p, dir)))


static func _store(list: Array) -> void:
	var f := FileAccess.open(folders_file, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify(list))


static func same_path(a: String, b: String) -> bool:
	return a.simplify_path().to_lower() == b.simplify_path().to_lower()  # Windows


static func is_project(dir: String) -> bool:
	return FileAccess.file_exists(dir.path_join("project.json"))


## The project folders in `dir` and one level below it (projects/_examples/...).
static func projects_in(dir: String) -> Array:
	var out: Array = []
	if not DirAccess.dir_exists_absolute(dir):
		return out
	for d: String in DirAccess.get_directories_at(dir):
		var p := dir.path_join(d)
		if d.ends_with(".jc3proj"):
			if is_project(p):
				out.append(p)
			continue
		for e: String in DirAccess.get_directories_at(p):
			if e.ends_with(".jc3proj") and is_project(p.path_join(e)):
				out.append(p.path_join(e))
	return out


# ---------------------------------------------------------------- one project

## When the project was last saved (every save writes project.json).
static func saved_time(path: String) -> int:
	return FileAccess.get_modified_time(path.path_join("project.json"))


static func _json(path: String) -> Dictionary:
	if not FileAccess.file_exists(path):
		return {}
	var v = JSON.parse_string(FileAccess.get_file_as_string(path))
	return v if v is Dictionary else {}


## The switched-on islands of a project: [{name, origin: Vector2 (world X, Z of the corner), cells: Vector2i}].
static func islands_of(path: String) -> Array:
	var out: Array = []
	var layers = _json(path.path_join("project.json")).get("layers", [])
	for d in (layers if layers is Array else []):
		var l := _json(path.path_join("layers").path_join(str(d)).path_join("layer.json"))
		if str(l.get("kind", "")) != "island" or not bool(l.get("enabled", true)):
			continue
		var o = l.get("origin", [0, 0])
		var t = l.get("terrain", {})
		var n = t.get("cells", [1, 1]) if t is Dictionary else [1, 1]
		if o is Array and o.size() == 2 and n is Array and n.size() == 2:
			out.append({"name": str(l.get("name", d)), "origin": Vector2(float(o[0]), float(o[1])), "cells": Vector2i(int(n[0]), int(n[1]))})
	return out


static func name_of(path: String) -> String:
	return str(_json(path.path_join("project.json")).get("name", path.get_file().get_basename()))


static func build_dir_of(path: String) -> String:
	return EditorContext.build_dir_of(_json(path.path_join("project.json")))


## The entry of one project folder. `mods` = the mods of the game's profile (PlayFlow.profile_mods).
static func describe(path: String, game_dir: String, mods: Array) -> Dictionary:
	var pj := _json(path.path_join("project.json"))
	var nm := str(pj.get("name", path.get_file().get_basename()))
	var islands := islands_of(path)
	var ext := Rect2()
	for i in islands.size():
		var r := Rect2(islands[i]["origin"], Vector2(islands[i]["cells"]) * CELL)
		ext = r if i == 0 else ext.merge(r)
	var fmt := JC3ProjLoader.format_quick(path)
	var place := place_text(ext.get_center(), world_of(pj)) if not islands.is_empty() else ""
	return {"path": path, "name": nm, "mod": PlayFlow.slug(nm), "islands": islands, "km": Vector2i((ext.size / 1024.0).round()), "place": place,
		"saved": saved_time(path), "state": state_of(nm, saved_time(path), game_dir, mods), "example": path.get_base_dir().get_file() == "_examples",
		"refused": "" if fmt.is_empty() else format_text(fmt), "broken": str(fmt.get("state", "")) == "bad"}


static func format_text(fmt: Dictionary) -> String:
	match str(fmt.get("state", "")):
		"older":
			return "Made with an older version of the editor. Open it to convert it."
		"newer":
			return "Made with a newer version of the editor"
	return str(fmt.get("why", "Its files cannot be read"))


## The world a project is made for (project.json `world`; none = the original 32 km).
static func world_of(pj: Dictionary) -> Rect2:
	var w = pj.get("world")
	if not w is Dictionary or not w.get("origin") is Array or (w["origin"] as Array).size() != 2:
		return Rect2(-16384, -16384, 32768, 32768)
	return Rect2(float(w["origin"][0]), float(w["origin"][1]), float(w.get("size", 32768)), float(w.get("size", 32768)))


## Where a point lies in the world, in words ("north-west", "centre"); north = -Z.
static func place_text(p: Vector2, world: Rect2) -> String:
	var u := (p - world.position) / world.size
	var ns := "north" if u.y < 0.36 else "south" if u.y > 0.64 else ""
	var ew := "west" if u.x < 0.36 else "east" if u.x > 0.64 else ""
	return "centre" if ns + ew == "" else ns + ("-" if ns != "" and ew != "" else "") + ew


static func state_of(project_name: String, saved: int, game_dir: String, mods: Array) -> String:
	var mod := PlayFlow.slug(project_name)
	if not mods.has(mod):
		return OUT
	return OLDER if SyncState.saved_older(saved, FileAccess.get_modified_time(PlayFlow.mod_dir(mod, game_dir).path_join("mod.json"))) else IN_GAME


# ---------------------------------------------------------------- the whole list

## Every entry: newest first, examples after the user's own, then what is in the game without a project here.
static func entries(projects_dir: String, recent: Array, game_dir: String) -> Array:
	var paths: Array = []
	var seen := {}
	var found := projects_in(projects_dir)
	for d: String in added_folders():
		found.append_array(projects_in(d))
	for p: String in found + recent:
		p = p.simplify_path()
		if is_project(p) and not seen.has(p.to_lower()):
			seen[p.to_lower()] = true
			paths.append(p)
	var mods := PlayFlow.profile_mods(game_dir)
	var out: Array = paths.map(func(p: String) -> Dictionary: return describe(p, game_dir, mods))
	out.sort_custom(func(a: Dictionary, b: Dictionary) -> bool:
		if a["example"] != b["example"]:
			return b["example"]
		return a["saved"] > b["saved"] if a["saved"] != b["saved"] else str(a["name"]) < str(b["name"]))
	var here := out.map(func(e: Dictionary) -> String: return e["mod"])
	for m: String in mods:
		if m != PackageDialog.LIVE_MOD and not here.has(m):
			out.append({"path": "", "name": m, "mod": m, "islands": [], "km": Vector2i.ZERO, "place": "",
				"saved": FileAccess.get_modified_time(PlayFlow.mod_dir(m, game_dir).path_join("mod.json")), "state": IN_GAME, "example": false,
				"refused": "", "broken": false})
	return out


## The entries whose name, folder or place holds every word of `text`.
static func filter(list: Array, text: String) -> Array:
	var words := text.to_lower().split(" ", false)
	return list.filter(func(e: Dictionary) -> bool:
		var hay := " ".join([e["name"], e["path"], e["place"], " ".join((e["islands"] as Array).map(func(i: Dictionary) -> String: return i["name"]))]).to_lower()
		return Array(words).all(func(w: String) -> bool: return hay.contains(w)))


# ---------------------------------------------------------------- words

static func state_text(state: String) -> String:
	return {IN_GAME: "In the game", OLDER: "In the game, but changed since", OUT: "Not in the game"}.get(state, "")


## "8 × 4 km" / "8 × 4 km, 2 islands"; "" without islands.
static func size_text(e: Dictionary) -> String:
	var n: int = (e["islands"] as Array).size()
	if n == 0:
		return ""
	return "%d × %d km" % [e["km"].x, e["km"].y] + (", %d islands" % n if n > 1 else "")


## "today, 14:32", "yesterday, 09:10", "2026-11-03" in local time.
static func time_text(t: int, now: int = -1) -> String:
	if t <= 0:
		return ""
	var bias := int(Time.get_time_zone_from_system().get("bias", 0)) * 60
	var at := t + bias
	var today := ((now if now >= 0 else int(Time.get_unix_time_from_system())) + bias) / 86400
	var hm := Time.get_time_string_from_unix_time(at).left(5)
	match today - at / 86400:
		0:
			return "today, " + hm
		1:
			return "yesterday, " + hm
	return Time.get_date_string_from_unix_time(at)


# ---------------------------------------------------------------- pictures (tools/editor/project_previews.py)

static var previews_dir := ""  ## tests point it elsewhere; "" = build/cache/project_previews


static func pictures_dir() -> String:
	return previews_dir if previews_dir != "" else Paths.workspace().path_join("build/cache/project_previews")


## The last known pictures: {project folder in lower case: {png: absolute path} | {error: why there is none}}. A picture may be of an earlier state
## until the drawing job has looked at the project.
static func pictures() -> Dictionary:
	var out := {}
	var d = _json(pictures_dir().path_join("index.json")).get("projects")
	for p: String in (d if d is Dictionary else {}):
		var e = d[p]
		if not e is Dictionary:
			continue
		var png := pictures_dir().path_join(str(e.get("png", "")).get_file())
		if e.has("png") and FileAccess.file_exists(png):
			out[p] = {"png": png}
		elif e.has("error"):
			out[p] = {"error": str(e["error"])}
	return out


## The job that brings the pictures of `paths` up to date: one line per project (parse_picture).
static func picture_job(paths: Array) -> Dictionary:
	DirAccess.make_dir_recursive_absolute(pictures_dir())
	var list := pictures_dir().path_join("request_%d.txt" % OS.get_process_id())
	var f := FileAccess.open(list, FileAccess.WRITE)
	if f == null:
		return {}
	f.store_string("\n".join(PackedStringArray(paths)))
	f.close()
	return BuildRunner.py_job("project pictures", "tools/editor/project_previews.py", ["ensure", "--list", list, "--out", pictures_dir()])


## A line of that job: {path, png} or {path, error}; {} for any other line.
static func parse_picture(line: String) -> Dictionary:
	var p := line.split("\t")
	if p.size() != 3 or not p[0] in ["ready", "failed"]:
		return {}
	return {"path": p[1], "png" if p[0] == "ready" else "error": p[2]}
