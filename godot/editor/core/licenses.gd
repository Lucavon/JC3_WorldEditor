class_name Licenses
extends RefCounted
## Help > Licences: what the window lists and where each text comes from.
##
## An installed release carries `licenses/index.json` in the workspace (written by tools/release/licenses.py): an ordered list of
## {title, group, file}, `file` relative to the workspace. That index is the list; the setup wizard's final page reads the same one.
## A developer checkout has no index: it shows our own licence and the overview of third-party parts from where they live in the repo.
## After those come two entries no file holds: the licence of the Godot engine this editor runs on, and the licences of the
## components inside that engine, both asked of the running engine itself (so they are always the ones of the engine in use).

const INDEX := "licenses/index.json"
## Where the two texts of a developer checkout are (a release has them at its root, named by the index).
const CHECKOUT := [
	["JC3 Map Editor", "This program", "LICENSE"],
	["Third-party parts: overview", "This program", "tools/release/THIRD-PARTY.md"],
]
const ENGINE_GROUP := "The engine this editor runs on"


## [{title, group, file}] or [{title, group, engine}] in list order. `file` is absolute. Rows whose file is missing are left out.
static func entries(workspace: String = "") -> Array:
	var ws := Paths.workspace() if workspace == "" else workspace
	var out: Array = []
	var rows: Array = []
	var index := ws.path_join(INDEX)
	var parsed: Variant = JSON.parse_string(FileAccess.get_file_as_string(index)) if FileAccess.file_exists(index) else null
	if parsed is Array:
		rows = parsed
	else:
		for c: Array in CHECKOUT:
			rows.append({"title": c[0], "group": c[1], "file": c[2]})
	for r: Variant in rows:
		if not (r is Dictionary) or not (r.get("file") is String):
			continue
		var path := ws.path_join(str(r["file"]))
		if FileAccess.file_exists(path):
			out.append({"title": str(r.get("title", r["file"])), "group": str(r.get("group", "")), "file": path})
	out.append({"title": "Godot Engine", "group": ENGINE_GROUP, "engine": "license"})
	out.append({"title": "Components inside Godot", "group": ENGINE_GROUP, "engine": "components"})
	return out


## The text of one entry.
static func text_of(entry: Dictionary) -> String:
	if entry.has("file"):
		return FileAccess.get_file_as_string(str(entry["file"]))
	if entry.get("engine") == "license":
		return "Godot Engine %s\n\n%s" % [Engine.get_version_info().get("string", ""), Engine.get_license_text()]
	return engine_components()


## Every component the running engine names, with its copyright lines, then each licence text once.
static func engine_components() -> String:
	var lines := PackedStringArray()
	var used: Dictionary = {}
	for c: Dictionary in Engine.get_copyright_info():
		lines.append(str(c.get("name", "")))
		for part: Dictionary in c.get("parts", []):
			for who: Variant in part.get("copyright", []):
				lines.append("    (c) %s" % who)
			lines.append("    Licence: %s" % part.get("license", ""))
			for name: String in str(part.get("license", "")).replace(" and ", " or ").split(" or "):
				used[name.strip_edges()] = true
		lines.append("")
	var texts: Dictionary = Engine.get_license_info()
	for name: String in texts:
		if used.is_empty() or used.has(name):
			lines.append("-".repeat(78))
			lines.append(name)
			lines.append("")
			lines.append(str(texts[name]))
			lines.append("")
	return "\n".join(lines)
