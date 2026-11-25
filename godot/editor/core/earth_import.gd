class_name EarthImport
extends RefCounted
## W5 (docs/work-plans/world-map.md, europe-next.md): the Earth dialog's engine. Plain data and no UI. The planner is tools/editor/earth_import.py
## (the same code the command line runs, tested there); the editor hands it the layer's CURRENT entities (unsaved edits included), gets the layer's whole new
## entity list back and applies it to the document as one undo step (EarthImportCommand). Nothing is written to the project folder by the import:
## Save does that, like for every other edit. The generated sources live in build/earth/<profile>/ (regions.json, capitals.json).

const TAG_REGIONS := "earth"
const TAG_CAPITALS := "earth_capitals"
const TAG_ROADS := "earth_roads"
const KINDS := ["region", "province", "restart_point", "group", "settlement", "building", "prop", "road"]
const KIND_LABELS := {"region": "Regions", "province": "Countries (provinces)", "restart_point": "Restart points", "group": "City groups",
	"settlement": "Settlements", "building": "Buildings", "prop": "Chaos objects", "road": "Roads"}


static func script_path() -> String:
	return Paths.workspace().path_join("tools/editor/earth_import.py")


## Runs the importer (blocking: a thread, or a test). Returns {ok, text} with the process's output.
static func run(args: Array) -> Dictionary:
	var out: Array = []
	var a: Array = ["-X", "utf8", "-E", "-P", script_path()]
	a.append_array(args)
	var code := OS.execute(Paths.python(), a, out, true)
	return {"ok": code == 0, "code": code, "text": "".join(PackedStringArray(out.map(func(x) -> String: return str(x))))}


static func _last_json(text: String):
	var last := ""
	for line: String in text.split("\n", false):
		if line.strip_edges().begins_with("{"):
			last = line
	return JSON.parse_string(last) if last != "" else null


## The generated sources that fit the project's world: {world, sources: [{profile, dir, regions, capitals}]} or {error}.
static func info(project_dir: String) -> Dictionary:
	var r := run([project_dir, "--info"])
	var d = _last_json(r["text"])
	if not (d is Dictionary):
		return {"error": "no answer from earth_import.py: " + str(r["text"]).right(300)}
	return d


## What a roads file the user picked holds for this project's world: {ok, path, roads, km} or {ok: false, error}.
static func roads_info(project_dir: String, file: String) -> Dictionary:
	var r := run([project_dir, "--roads-info", file])
	var d = _last_json(r["text"])
	return d if d is Dictionary else {"ok": false, "error": "no answer from earth_import.py: " + str(r["text"]).right(200)}


## The project's imported things: {regions: n, cities: {key: n}} counted from the document's tags (the `gen` key of an entity).
static func imported(doc: Document, layer: String) -> Dictionary:
	var out := {"regions": 0, "other_earth": 0, "cities": [], "roads": 0}
	for e: Entity in doc.entities.values():
		if e.kind == "layer" or doc.layer_of(e.id) != layer:
			continue
		var tag := str(e.extra.get("gen", ""))
		if tag == TAG_REGIONS:
			out["regions"] = int(out["regions"]) + 1
		elif tag == TAG_ROADS:
			out["roads"] = int(out["roads"]) + 1
		elif tag == TAG_CAPITALS and e.kind == "group":
			out["cities"].append(str(e.props.get("name", "")))
	return out


## How many entities of the layer are hand-made (no import tag): the number the dialog promises not to touch.
static func hand_made(doc: Document, layer: String) -> int:
	var n := 0
	for e: Entity in doc.entities.values():
		if e.kind != "layer" and doc.layer_of(e.id) == layer and not (str(e.extra.get("gen", "")) in [TAG_REGIONS, TAG_CAPITALS, TAG_ROADS]):
			n += 1
	return n


## The island layer an import goes into: the first island layer of the document ("" = none).
static func target_layer(doc: Document) -> String:
	for id: String in doc.ids_of_kind("layer"):
		if str(doc.get_entity(id).props.get("kind", "island")) == "island":
			return id
	return ""


## Plans an import without touching the document or the project. `opts`: {regions: path or "", capitals: path or "", cities: Array of keys,
## prune: bool, placeholders: bool}. Returns {ok, summary, entities, error}; `entities` is the layer's whole new list (entities.json form).
static func plan(project_dir: String, doc: Document, layer: String, opts: Dictionary) -> Dictionary:
	var mem := prepare(doc, layer)
	if mem == "":
		return {"ok": false, "summary": {}, "entities": [], "error": "cannot write the plan's input below build/earth_dialog"}
	return run_plan(project_dir, layer, mem, opts)


## Main thread: the layer's current entities as the planner's input file ("" when it cannot be written). run_plan() deletes it.
static func prepare(doc: Document, layer: String) -> String:
	var tmp := Paths.workspace().path_join("build/earth_dialog")
	DirAccess.make_dir_recursive_absolute(tmp)
	var mem := tmp.path_join("layer_%d_%d.json" % [OS.get_process_id(), Time.get_ticks_usec()])
	var f := FileAccess.open(mem, FileAccess.WRITE)
	if f == null:
		return ""
	f.store_string(JsonOut.dumps({"entities": JC3ProjLoader.layer_entities(doc, layer)}))
	f.close()
	return mem


## Any thread (it touches no document): runs the planner on a prepared input.
static func run_plan(project_dir: String, layer: String, mem: String, opts: Dictionary) -> Dictionary:
	var out := mem.get_basename() + "_plan.json"
	var args: Array = [project_dir, "--layer", layer, "--dry-run", "--entities-in", mem, "--plan-out", out, "--json"]
	if str(opts.get("regions", "")) != "":
		args.append_array(["--regions", str(opts["regions"])])
	else:
		args.append("--no-regions")
	var cities: Array = opts.get("cities", [])
	if str(opts.get("capitals", "")) != "":
		args.append_array(["--capitals", str(opts["capitals"]), "--cities", ",".join(PackedStringArray(cities)) if not cities.is_empty() else "none"])
	else:
		args.append("--no-capitals")
	if str(opts.get("roads", "")) != "":
		args.append_array(["--roads", str(opts["roads"])])
	else:
		args.append("--no-roads")  # without the flag the importer takes the profile's roads.json when there is one
	if not bool(opts.get("prune", true)):
		args.append("--no-prune")
	if not bool(opts.get("placeholders", true)):
		args.append("--keep-placeholders")
	var r := run(args)
	DirAccess.remove_absolute(mem)
	var res := {"ok": false, "summary": {}, "entities": [], "error": ""}
	if FileAccess.file_exists(out):
		var d = JSON.parse_string(FileAccess.get_file_as_string(out))
		DirAccess.remove_absolute(out)
		if d is Dictionary:
			res["summary"] = d.get("summary", {})
			res["entities"] = d.get("entities", [])
			res["ok"] = (res["summary"] as Dictionary).get("errors", ["?"]).is_empty()
			return res
	var msg := str(r["text"]).strip_edges()
	res["error"] = msg.right(400) if msg != "" else "earth_import.py failed (exit %d)" % int(r["code"])
	return res


## Applies a plan to the document as one undo step. Returns the command (null when the plan changes nothing or the document is frozen).
static func apply(doc: Document, layer: String, entities: Array) -> EarthImportCommand:
	var cmd := EarthImportCommand.new(doc, layer, entities)
	if cmd.is_empty():
		return null
	if doc.frozen:
		doc.bus.edit_refused.emit("Import Earth data")
		return null
	doc.execute(cmd)
	return cmd


## The lines of the preview under the table: what is kept, what goes, what to look at. [{text, level}] with level "dim" | "warn" | "error".
static func notes(summary: Dictionary) -> Array:
	var out: Array = []
	if summary.is_empty():
		return out
	out.append({"text": "Your own %d entities are not touched: only things marked as imported are replaced." % int(summary.get("hand_made_kept", 0)), "level": "dim"})
	var ph: Array = summary.get("placeholders_removed", [])
	if not ph.is_empty():
		out.append({"text": "The placeholder %s %s: the real regions replace %s." % [" and ".join(PackedStringArray(ph.map(func(x) -> String: return str(x)))),
			"go" if ph.size() > 1 else "goes", "them" if ph.size() > 1 else "it"], "level": "dim"})
	var owned: Array = summary.get("hand_owned", [])
	if not owned.is_empty():
		out.append({"text": "%d imported entities lost their import mark (you took it off to keep your edits): they are left as they are." % owned.size(), "level": "dim"})
	var rf: Dictionary = summary.get("restart_follow", {})
	if int(rf.get("points", 0)) > 0:  # rd-pilot finding 2: a road's bank buries a restart point at a fixed height, or the build refuses it
		var n := int(rf["points"])
		var t := "%d restart point%s the ground: the roads change it, and a point at a fixed height would be buried or refused by the build." % [n, " follows" if n == 1 else "s follow"]
		if int(rf.get("switched", 0)) > 0:
			t += " %d switch%s from a fixed height now." % [int(rf["switched"]), "es" if int(rf["switched"]) == 1 else ""]
		out.append({"text": t, "level": "dim"})
	for w: String in summary.get("warnings", []):
		out.append({"text": w, "level": "warn"})
	for e: String in summary.get("errors", []):
		out.append({"text": e, "level": "error"})
	return out


## The table rows of a summary: [[label, added, changed, unchanged, removed]] in KINDS order, then any other kind, then the total.
static func table(summary: Dictionary) -> Array:
	var rows: Array = []
	var kinds: Dictionary = summary.get("kinds", {})
	var order: Array = []
	for k: String in KINDS:
		if kinds.has(k):
			order.append(k)
	for k: String in kinds:
		if not order.has(k):
			order.append(k)
	for k: String in order:
		var c: Dictionary = kinds[k]
		rows.append([KIND_LABELS.get(k, k), int(c.get("added", 0)), int(c.get("changed", 0)), int(c.get("unchanged", 0)), int(c.get("removed", 0))])
	var t: Dictionary = summary.get("total", {})
	rows.append(["Total", int(t.get("added", 0)), int(t.get("changed", 0)), int(t.get("unchanged", 0)), int(t.get("removed", 0))])
	return rows


## "Nothing to change" / "449 things will be added, 3 replaced, 2 removed" for the preview's headline.
static func headline(summary: Dictionary) -> String:
	if summary.is_empty():
		return ""
	var t: Dictionary = summary.get("total", {})
	var a := int(t.get("added", 0))
	var c := int(t.get("changed", 0))
	var r := int(t.get("removed", 0)) + (summary.get("placeholders_removed", []) as Array).size()
	if a + c + r == 0:
		return "Nothing to change: this project already has exactly this data."
	var parts: Array = []
	if a > 0:
		parts.append("%d added" % a)
	if c > 0:
		parts.append("%d replaced" % c)
	if r > 0:
		parts.append("%d removed" % r)
	return "Will change: " + ", ".join(PackedStringArray(parts)) + "."
