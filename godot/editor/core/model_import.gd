class_name ModelImport
extends RefCounted
## S3D-X: the engine of File > Import model... Plain data and no UI. Everything is done by tools/editor/import_mesh.py (the same code the builder
## and the tests use): `plan` reads a .glb / .gltf / .obj and says what it holds, `apply` stores it as a project model (<project>/models/<name>/:
## mesh.glb + model.json), `list` / `remove` / `settings` manage them. A project model is placed like any model: its entry in the model browser is
## `project:<name>` (category "Project models"); the build turns it into the game files (tools/re/mesh_model.py).

const UNITS := [["metres", 1.0], ["centimetres", 0.01], ["millimetres", 0.001], ["inches", 0.0254], ["feet", 0.3048]]
const PIVOTS := [["origin", "As in the file"], ["bottom", "Bottom centre (stands on the ground)"], ["centre", "Centre of the box"]]
const COLLISIONS := [["decomp", "Convex pieces (solid, fits holes)"], ["hull", "One convex hull (fast)"], ["none", "None (walk through)"]]
const MODES := [["own", "Own texture"], ["flat", "Flat colour"], ["vanilla", "Vanilla rock"]]
## The terrain target's ground per Blender material (ground_looks.json keys; "auto" = by the material's name, "" = the terrain's own slope / height rule).
const LOOKS := [["auto", "Auto (by name)"], ["", "Terrain's own"], ["rock", "Rock"], ["meadow", "Meadow"], ["scrub", "Scrub"], ["beach", "Beach sand"],
	["gravel", "Gravel"], ["forest", "Forest"], ["snow_pines", "Snow"]]
const DEFAULT_TRIS := 30000


static func script_path() -> String:
	return Paths.workspace().path_join("tools/editor/import_mesh.py")


## Runs import_mesh.py (blocking: a thread, or a test). Returns {ok, code, text}.
static func run(args: Array) -> Dictionary:
	var out: Array = []
	var a: Array = ["-X", "utf8", "-E", "-P", script_path()]
	a.append_array(args)
	var code := OS.execute(Paths.python(), a, out, true)
	return {"ok": code == 0, "code": code, "text": "".join(PackedStringArray(out.map(func(x: Variant) -> String: return str(x))))}


## The script's answer: its last JSON line (a Dictionary / Array) or {"error": ...}.
static func answer(r: Dictionary) -> Variant:
	var last := ""
	for line: String in str(r["text"]).split("\n", false):
		var t := line.strip_edges()
		if t.begins_with("{") or t.begins_with("["):
			last = t
	var v: Variant = JSON.parse_string(last) if last != "" else null
	if v == null:
		return {"error": "no answer from import_mesh.py: " + str(r["text"]).right(300)}
	return v


## What a file holds ({source, tris, size, materials [{name, tris, texture, texture_size, mode}], notes, warnings, glb} or {error}).
static func plan(file: String, up: String, unit: float, glb_out: String) -> Dictionary:
	var v: Variant = answer(run(["plan", file, "--up", up, "--unit", str(unit), "--glb", glb_out]))
	return v if v is Dictionary else {"error": "unexpected answer from import_mesh.py"}


## The settings as a JSON file (a command line argument with quotes does not survive Windows): its path.
static func _settings_file(settings: Dictionary) -> String:
	var p := ProjectSettings.globalize_path("user://model_import_settings.json")
	var f := FileAccess.open(p, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify(settings))
		f.close()
	return p


## Stores the file as the project model `name`. Returns the record or {error}.
static func apply(project_dir: String, model_name: String, file: String, up: String, unit: float, settings: Dictionary, overwrite: bool) -> Dictionary:
	var args: Array = ["apply", project_dir, model_name, file, "--up", up, "--unit", str(unit), "--settings-file", _settings_file(settings)]
	if overwrite:
		args.append("--overwrite")
	var v: Variant = answer(run(args))
	return v if v is Dictionary else {"error": "unexpected answer from import_mesh.py"}


static func set_settings(project_dir: String, model_name: String, settings: Dictionary) -> Dictionary:
	var v: Variant = answer(run(["settings", project_dir, model_name, "--settings-file", _settings_file(settings)]))
	return v if v is Dictionary else {"error": "unexpected answer from import_mesh.py"}


## The op-log record that stamps the project model into the terrain (the sculpt volume's mesh stamp: tools/native/crates/sculpt3d/src/stamp.rs): {tool "stamp",
## op, m, verts, idx, bbox, ...} or {error}. pos = [x, y, z] world, the model's origin.
static func terrain_record(project_dir: String, model_name: String, pos: Array, yaw: float, op: String, voxel: float) -> Dictionary:
	var args: Array = ["terrain-record", project_dir, model_name, str(pos[0]), str(pos[1]), str(pos[2]), "--yaw", str(yaw), "--op", op, "--voxel", str(voxel)]
	var v: Variant = answer(run(args))
	return v if v is Dictionary else {"error": "unexpected answer from import_mesh.py"}


static func remove(project_dir: String, model_name: String) -> Dictionary:
	var v: Variant = answer(run(["remove", project_dir, model_name]))
	return v if v is Dictionary else {"error": "unexpected answer from import_mesh.py"}


## The project's models (the records of <project>/models/*/model.json), read directly: no python.
static func records(project_dir: String) -> Array:
	var out: Array = []
	if project_dir == "":
		return out
	var base := project_dir.path_join("models")
	var d := DirAccess.open(base)
	if d == null:
		return out
	var names := d.get_directories()
	names.sort()
	for n: String in names:
		var f := base.path_join(n).path_join("model.json")
		if not FileAccess.file_exists(f):
			continue
		var v: Variant = JSON.parse_string(FileAccess.get_file_as_string(f))
		if v is Dictionary and str((v as Dictionary).get("name", "")) != "":
			out.append(v)
	return out


## "rock_test.glb" -> "rock_test": a lower-case identifier for the model's name.
static func default_name(file: String) -> String:
	var s := file.get_file().get_basename().to_lower()
	var rx := RegEx.create_from_string("[^a-z0-9_]+")
	s = rx.sub(s, "_", true).strip_edges()
	while s.begins_with("_"):
		s = s.substr(1)
	while s.ends_with("_"):
		s = s.left(s.length() - 1)
	return s.left(40) if s != "" else "model"


static func valid_name(s: String) -> bool:
	return RegEx.create_from_string("^[a-z0-9_]{1,40}$").search(s) != null
