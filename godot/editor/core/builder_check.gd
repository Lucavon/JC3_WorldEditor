class_name BuilderCheck
extends RefCounted
## R3-e (plan §R3.1 "Builder pre-checks"): the builder's pre-checkable rules for the editor's current (unsaved) state:
## `python tools/editor/build.py check <project> --entities <overlay> --json` (tools/editor/precheck.py). The rows go to
## ctx.validator as the background source "builder" with the builder's rule ids (the same ids as the editor's own warnings: the
## builder's error wins the de-duplication). BuilderCheckRunner runs it 1.5 s after edits pause; Play's pre-flight runs it fresh.
## Plain data (core rule 1.1).

const SOURCE := "builder"

var ok := true
var rows: Array = []  ## [{rule, severity, entity, field, text, pos}] (pos: Vector2 world X/Z of a place without an entity, else null)
var seconds := 0.0
var failed := ""  ## why there is no answer ("" = an answer)


static func script_path() -> String:
	return Paths.workspace().path_join("tools/editor/build.py")


static func overlay_file() -> String:
	return Paths.workspace().path_join("build/builder_check/overlay_%d.json" % OS.get_process_id())


## Writes the document's island layers for the builder (main thread). "" when it cannot.
static func write_overlay(doc: Document) -> String:
	var f := overlay_file()
	DirAccess.make_dir_recursive_absolute(f.get_base_dir())
	var fa := FileAccess.open(f, FileAccess.WRITE)
	if fa == null:
		return ""
	fa.store_string(JsonOut.dumps(RoadCheck.overlay(doc)))
	fa.close()
	return f


## Runs the check on an overlay and waits (a thread, or the pre-flight). Never touches the document.
static func run_file(project_dir: String, overlay_path: String) -> BuilderCheck:
	var out: Array = []
	var py := Paths.python()
	var t0 := Time.get_ticks_msec()
	OS.execute(py, ["-X", "utf8", script_path(), "check", project_dir, "--entities", overlay_path, "--json"], out, true)
	DirAccess.remove_absolute(overlay_path)
	var r := parse("".join(PackedStringArray(out.map(func(x) -> String: return str(x)))))
	r.seconds = (Time.get_ticks_msec() - t0) / 1000.0
	return r


## The answer of `build.py check --json` (its last JSON line) as a BuilderCheck.
static func parse(text: String) -> BuilderCheck:
	var r := BuilderCheck.new()
	var last := ""
	for line: String in text.split("\n", false):
		if line.strip_edges().begins_with("{"):
			last = line
	var d = JSON.parse_string(last) if last != "" else null
	if not (d is Dictionary):
		r.failed = "no answer from build.py check: " + text.right(300)
		return r
	r.ok = bool(d.get("ok", true))
	for i: Dictionary in d.get("issues", []):
		if str(i.get("step", "")) == "schema":
			continue  # the editor evaluates the schema rules itself (SchemaRules)
		var pos = i.get("pos")  # a place without an entity (a wall too steep for the terrain mesh): the Problems row centres the map there
		r.rows.append({"rule": str(i["rule"]), "severity": str(i["severity"]), "entity": str(i["entity"]) if i.get("entity") != null else "",
			"field": str(i.get("field", "")), "text": str(i["text"]),
			"pos": Vector2(float(pos[0]), float(pos[1])) if pos is Array and (pos as Array).size() >= 2 else null})
	return r


static func run_sync(project_dir: String, doc: Document) -> BuilderCheck:
	var f := write_overlay(doc)
	if f == "":
		var r := BuilderCheck.new()
		r.failed = "cannot write the overlay"
		return r
	return run_file(project_dir, f)


## Hands the rows to the validator (unknown rule ids get a catalogue entry: the builder's own words are their text).
func publish(v: Validator) -> void:
	for r: Dictionary in rows:
		if not v.has_rule(r["rule"]):
			v.register({"id": r["rule"], "severity": r["severity"], "text": r["text"], "field": r["field"], "origin": "builder"})
	v.publish(SOURCE, rows)
