class_name Paths
extends RefCounted
## Where things are on disk (absolute, "/" separators). core/* uses this instead of reaching into ui/*; BuildRunner.workspace() delegates here.


## The workspace folder (godot/editor/../..).
static func workspace() -> String:
	return ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()


## The game folder (workspace/..): jc3mod.ini, jc3mod_link.json, dropzone.
static func game_dir() -> String:
	return workspace().path_join("..").simplify_path()


static var _installed_python := "?"  ## python_from(install.json), read once ("?" = not read yet)


## The Python interpreter every tool of the editor is started with; BuildRunner.python() delegates here. In this order: the
## environment variable JC3_PYTHON, the interpreter the installer chose (workspace/install.json "python"), "python" from PATH.
static func python() -> String:
	if OS.has_environment("JC3_PYTHON"):
		return OS.get_environment("JC3_PYTHON")
	if _installed_python == "?":
		_installed_python = python_from(workspace().path_join("install.json"))
	return _installed_python if _installed_python != "" else "python"


## The "python" of an install.json when it names a file that exists; "" otherwise (no file, not JSON, no key, the interpreter is gone:
## the editor then falls back to PATH, and the Setup check says what is wrong).
static func python_from(install_json: String) -> String:
	if not FileAccess.file_exists(install_json):
		return ""
	var d: Variant = JSON.parse_string(FileAccess.get_file_as_string(install_json))
	if d is Dictionary and d.get("python") is String and FileAccess.file_exists(d["python"]):
		return d["python"]
	return ""
