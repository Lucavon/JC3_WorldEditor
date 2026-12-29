class_name RecentProjects
extends RefCounted
## The "recently opened projects" list (user://recent_projects.json). Plain data helpers; BuildPlay (File > Recent), the project list and the loader use them.
## Editors started with their own session name (`--session=NAME` after `--`, or the JC3_EDITOR_SESSION environment variable) keep their own list
## (recent_projects_NAME.json): several editors on one PC (testers, side by side) no longer reopen each other's last project (P1).

const FILE := "user://recent_projects.json"
const MAX := 8

static var session_override := ""  ## tests set it; empty = the command line / environment decide


## The session's name: letters, digits, "-" and "_" only ("" = the shared list).
static func session() -> String:
	var name_ := session_override
	if name_ == "":
		for a: String in OS.get_cmdline_user_args():
			if a.begins_with("--session="):
				name_ = a.trim_prefix("--session=")
	if name_ == "":
		name_ = OS.get_environment("JC3_EDITOR_SESSION")
	var out := ""
	for c in name_:
		if c.is_valid_identifier() or c == "-" or (c >= "0" and c <= "9"):
			out += c
	return out


## The list file of this session.
static func file() -> String:
	var s := session()
	return FILE if s == "" else "user://recent_projects_%s.json" % s


static func _resolve(path: String) -> String:
	return path if path != "" else file()


## Project folders that still exist, newest first.
static func load_list(path: String = "") -> Array:
	path = _resolve(path)
	if not FileAccess.file_exists(path):
		return []
	var v = JSON.parse_string(FileAccess.get_file_as_string(path))
	var out: Array = []
	if v is Array:
		for p in v:
			if p is String and FileAccess.file_exists(String(p).path_join("project.json")):
				out.append(p)
	return out


## Puts path first, drops duplicates (case-insensitive: Windows) and keeps MAX entries.
static func push(list: Array, path: String) -> Array:
	var out: Array = [path]
	for p in list:
		if str(p).to_lower() != path.to_lower() and out.size() < MAX:
			out.append(p)
	return out


static func save(list: Array, path: String = "") -> void:
	var f := FileAccess.open(_resolve(path), FileAccess.WRITE)
	if f:
		f.store_string(JSON.stringify(list))
