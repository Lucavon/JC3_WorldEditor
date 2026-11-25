class_name HeightmapJob
extends RefCounted
## Gap 2 of build/reports/stamp-gap-research.md: a layer's heightmap from inside the editor. The work is tools/editor/heightmap_tools.py (a new file in the layer folder, never an
## overwrite); this class runs it and turns its answer into one undo step: the layer's `terrain.heightmap` points at the new file (and, for a bake, the sculpt is reset in the same
## step), so Undo gives the old file and the sculpt back together. Plain data (core rule 1.1).


static func script_path() -> String:
	return Paths.workspace().path_join("tools/editor/heightmap_tools.py")


## Runs the tool (blocking) and returns its JSON answer, {ok: false, error} when it gave none.
static func run(args: Array) -> Dictionary:
	var out: Array = []
	var a: Array = ["-X", "utf8", "-E", "-P", script_path()]
	a.append_array(args)
	a.append("--json")
	OS.execute(Paths.python(), a, out, true)
	var last := ""
	for line: String in "".join(PackedStringArray(out.map(func(x) -> String: return str(x)))).split("\n", false):
		if line.strip_edges().begins_with("{"):
			last = line
	var d = JSON.parse_string(last) if last != "" else null
	return d if d is Dictionary else {"ok": false, "error": "no answer from heightmap_tools.py: " + "".join(PackedStringArray(out.map(func(x) -> String: return str(x)))).right(300)}


static func info(project_dir: String, layer: String) -> Dictionary:
	return run(["info", project_dir, "--layer", layer])


## `low` / `high` (metres for 0 and the image's maximum; NAN = the layer's terrain.hm_range). south_up: the image is not north-up.
static func import_file(project_dir: String, layer: String, src: String, low: float = NAN, high: float = NAN, south_up := false) -> Dictionary:
	var a: Array = ["import", project_dir, "--layer", layer, "--src", src]
	if not is_nan(low):
		a.append_array(["--low", str(low)])
	if not is_nan(high):
		a.append_array(["--high", str(high)])
	if south_up:
		a.append("--south-up")
	return run(a)


static func bake(project_dir: String, layer: String) -> Dictionary:
	return run(["bake", project_dir, "--layer", layer])


## The undo step: the layer's heightmap is `file` (and `extra`, e.g. HeightChannel.reset_sculpt(), runs in the same step). Null when the document is frozen.
static func apply(doc: Document, layer: String, file: String, label: String, extra: Command = null) -> Command:
	if doc.frozen:
		doc.bus.edit_refused.emit(label)
		return null
	var cmds: Array = [Commands.SetProperty.new(layer, "terrain.heightmap", file, false)]
	if extra != null:
		cmds.append(extra)
	var b := Commands.Batch.new(cmds, label, doc.scope_of(layer))
	doc.execute(b)
	return b
