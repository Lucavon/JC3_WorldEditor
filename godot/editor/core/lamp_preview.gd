class_name LampPreview
extends RefCounted
## S3D-L: where the street lights of the roads would stand: the answer of tools/editor/lamp_preview.py (the builder's own road_lamps rules on the
## roads as they are now, unsaved edits included) as the model of the map's "Street lights" layer (ui/map/layers/lamp_layer.gd). Pure and
## static where possible so the tests can call it without a map. The Python side is the only place the rules live (no copy here).

var key := ""  ## signature() of the state it answers
var roads: Dictionary = {}  ## road name -> {style: String, lamps: int, dropped: Dictionary, at: PackedVector2Array}
var lamps := 0
var warnings: Array = []
var ground := true  ## false: no build of the project yet, so no water / slope test ran
var error := ""

static var last_output := ""


static func script_path() -> String:
	return Paths.workspace().path_join("tools/editor/lamp_preview.py")


static func overlay_file() -> String:
	return Paths.workspace().path_join("build/road_check/lamp_overlay_%d.json" % OS.get_process_id())


## The preview's answer from the script's output (its last JSON line), or null when it gave none.
static func parse(text: String, p_key: String = "") -> LampPreview:
	var d = null
	for line: String in text.split("\n"):
		line = line.strip_edges()
		if line.begins_with("{"):
			d = JSON.parse_string(line)
	if not (d is Dictionary):
		return null
	return from_dict(d, p_key)


static func from_dict(d: Dictionary, p_key: String = "") -> LampPreview:
	var m := LampPreview.new()
	m.key = p_key
	m.lamps = int(d.get("lamps", 0))
	m.warnings = d.get("warnings", [])
	m.ground = bool(d.get("ground", true))
	m.error = str(d.get("error", "")) if d.get("error") != null else ""
	var rs: Dictionary = d.get("roads", {})
	for name_: String in rs:
		var r: Dictionary = rs[name_]
		var pts := PackedVector2Array()
		for p in r.get("at", []):
			pts.append(Vector2(float(p[0]), float(p[1])))
		m.roads[name_] = {"style": str(r.get("style", "")), "lamps": int(r.get("lamps", 0)), "dropped": r.get("dropped", {}), "at": pts}
	return m


## True when some road of the document asks for lamps.
static func wanted(doc: Document) -> bool:
	for id_: String in doc.entities:
		var e: Entity = doc.entities[id_]
		if e.kind == "road" and str(e.props.get("lamps", "off")) != "off":
			return true
	return false


## What the preview depends on: the roads (all of them: a road without lamps is still a carriageway the others keep off), "" without lamps.
static func signature(doc: Document) -> String:
	return RoadCheck.signature(doc) if wanted(doc) else ""


## Writes the document's state for the script (main thread: it reads the document). The path, "" when it cannot be written.
static func write_overlay(doc: Document) -> String:
	var f := overlay_file()
	DirAccess.make_dir_recursive_absolute(f.get_base_dir())
	var fa := FileAccess.open(f, FileAccess.WRITE)
	if fa == null:
		return ""
	fa.store_string(JsonOut.dumps(RoadCheck.overlay(doc)))
	fa.close()
	return f


## Runs the script on an overlay file and waits for it (a thread calls this; no document access). null = no answer.
static func run_file(project_dir: String, overlay_path: String, p_key: String = "") -> LampPreview:
	var out: Array = []
	OS.execute(Paths.python(), ["-u", script_path(), project_dir, "--entities", overlay_path], out, true)
	DirAccess.remove_absolute(overlay_path)
	last_output = "\n".join(PackedStringArray(out.map(func(x) -> String: return str(x))))
	return parse(last_output, p_key)


## write_overlay + run_file on the calling thread (the tests).
static func run_sync(project_dir: String, doc: Document, p_key: String = "") -> LampPreview:
	var f := write_overlay(doc)
	return null if f == "" else run_file(project_dir, f, p_key)
