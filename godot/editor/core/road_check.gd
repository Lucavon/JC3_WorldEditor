class_name RoadCheck
extends RefCounted
## S2: what the BUILDER would refuse about the roads and rails of the open project (tools/editor/road_check.py, `build.py check-roads`).
## The editor holds no road rule of its own: it hands the builder the entities as they are now (unsaved edits included), reads back the
## issues (rule, the build's own message, the failing stretches in world metres, the control-point segments / nodes they touch) and
## draws them (ui/map/layers/road_check_layer.gd). Pure and static where possible so the tests can call it without a map.
## RD-11: `bores` = the road tunnels the same check finds (r6_track.bore_curves on the check's ground): the Bores map layer draws them.
## Issue: {severity, rule, kind, entity (id), name, msg, pos: Vector2 | null, runs: Array[PackedVector2Array], segments, nodes, also}.
## `also` = a copy for the other line of a crossing (marks it, not counted in `errors`).

var ok := true
var errors := 0
var warnings := 0
var roads := 0
var note := ""
var issues: Array = []
var by_entity: Dictionary = {}  ## entity id -> its issues
var key := ""  ## signature(doc) of the entities this result was made for
var bores: Array = []  ## RD-11 road tunnels the check's ground gives: {road (name), line: PackedVector2Array (world, along the road), y0, y1, length, r}
var bore_roads: Array = []  ## a window check: the names of the roads whose bores this answer replaces (their old ones go, the others stay)
var window: Dictionary = {}  ## a window check (road_window.py): {cells, seeds, lines}; empty = the whole layer was checked


## The result of the script's output (one JSON object on its last line; anything before it is ignored), null when there is none.
static func parse(text: String, p_key: String = "") -> RoadCheck:
	var json := ""
	for l: String in text.split("\n"):
		if l.begins_with("{"):
			json = l
	if json == "":
		return null
	var d = JSON.parse_string(json)
	if not (d is Dictionary):
		return null
	return from_dict(d, p_key)


## The result of the script's output as a dictionary ({ok, errors, warnings, roads, note, window, issues: [rows]}); RL-5: the live road
## worker's rows (its `issues`, the same format) go through here too.
static func from_dict(d: Dictionary, p_key: String = "") -> RoadCheck:
	var r := RoadCheck.new()
	r.key = p_key
	r.ok = bool(d.get("ok", true))
	r.errors = int(d.get("errors", 0))
	r.warnings = int(d.get("warnings", 0))
	r.roads = int(d.get("roads", 0))
	r.note = str(d.get("note", "")) if d.get("note") != null else ""
	r.window = d.get("window") if d.get("window") is Dictionary else {}
	r.bore_roads = Array(d.get("bore_roads", []))
	for raw: Dictionary in d.get("bores", []):
		var pts := PackedVector2Array()
		for q: Array in raw.get("line", []):
			pts.append(Vector2(float(q[0]), float(q[1])))
		r.bores.append({"road": str(raw.get("road", "")), "line": pts, "y0": float(raw.get("y0", 0.0)), "y1": float(raw.get("y1", 0.0)),
			"length": float(raw.get("length", 0.0)), "r": float(raw.get("r", 0.0))})
	for raw: Dictionary in d.get("issues", []):
		var i := {"severity": str(raw.get("severity", "error")), "rule": str(raw.get("rule", "")), "kind": str(raw.get("kind", "road")),
			"entity": str(raw.get("entity", "")) if raw.get("entity") != null else "", "name": str(raw.get("name", "")), "msg": str(raw.get("msg", "")),
			"pos": null, "runs": [], "segments": [], "nodes": [], "also": bool(raw.get("also", false))}
		var p = raw.get("pos")
		if p is Array and p.size() == 2:
			i["pos"] = Vector2(float(p[0]), float(p[1]))
		for run: Array in raw.get("runs", []):
			var pv := PackedVector2Array()
			for q: Array in run:
				pv.append(Vector2(float(q[0]), float(q[1])))
			(i["runs"] as Array).append(pv)
		for k: String in ["segments", "nodes"]:
			for v in raw.get(k, []):
				(i[k] as Array).append(int(v))
		r.issues.append(i)
		if i["entity"] != "":
			if not r.by_entity.has(i["entity"]):
				r.by_entity[i["entity"]] = []
			(r.by_entity[i["entity"]] as Array).append(i)
	return r


func issues_of(id: String) -> Array:
	return by_entity.get(id, [])


## Control-point indices of road `id` with any invalid stretch / segment attached (sorted, unique).
func bad_nodes(id: String) -> Array:
	var s := {}
	for i: Dictionary in issues_of(id):
		if i["severity"] == "error":
			for n: int in i["nodes"]:
				s[n] = true
	var out: Array = s.keys()
	out.sort()
	return out


## Every failing stretch of `id` (world X/Z polylines).
func bad_runs(id: String) -> Array:
	var out: Array = []
	for i: Dictionary in issues_of(id):
		if i["severity"] == "error":
			out.append_array(i["runs"])
	return out


func has_errors(id: String) -> bool:
	for i: Dictionary in issues_of(id):
		if i["severity"] == "error":
			return true
	return false


## `run` (world points) on the screen with at least `min_px` of length: a short stretch (one bad sample is a point) is stretched about its
## middle along its direction (horizontal when it has none), so a red mark is never too small to see at any zoom.
static func screen_run(run: PackedVector2Array, to_screen: Callable, min_px: float) -> PackedVector2Array:
	var out := PackedVector2Array()
	var len := 0.0
	for w in run:
		out.append(to_screen.call(w))
		if out.size() > 1:
			len += out[out.size() - 1].distance_to(out[out.size() - 2])
	if out.is_empty() or len >= min_px:
		return out
	var mid := (out[0] + out[out.size() - 1]) * 0.5
	var dir := out[out.size() - 1] - out[0]
	dir = dir.normalized() if dir.length() > 0.001 else Vector2.RIGHT
	return PackedVector2Array([mid - dir * min_px * 0.5, mid + dir * min_px * 0.5])


## The message of the issue nearest to world point `w` within `tol_m` (a failing stretch or a marked node), "" when none: the hover text.
func text_at(doc: Document, w: Vector2, tol_m: float) -> String:
	var best := ""
	var best_d := tol_m
	for i: Dictionary in issues:
		if i["severity"] != "error":
			continue
		var d := INF
		for run: PackedVector2Array in i["runs"]:
			for k in run.size():
				d = minf(d, w.distance_to(run[k]) if run.size() == 1 else _seg_dist(w, run[k], run[mini(k + 1, run.size() - 1)]))
		var pts: PackedVector2Array = Curves.world_points(doc, i["entity"]) if i["entity"] != "" and doc.has_entity(i["entity"]) else PackedVector2Array()
		for n: int in i["nodes"]:
			if n >= 0 and n < pts.size():
				d = minf(d, w.distance_to(pts[n]))
		if d < best_d:
			best_d = d
			best = "%s (%s): %s" % [i["rule"], i["name"], i["msg"]]
	return best


static func _seg_dist(p: Vector2, a: Vector2, b: Vector2) -> float:
	var ab := b - a
	var l2 := ab.length_squared()
	if l2 < 0.000001:
		return p.distance_to(a)
	return p.distance_to(a + ab * clampf((p - a).dot(ab) / l2, 0.0, 1.0))


# --- asking the builder ------------------------------------------------------------------------

## What the check depends on: every road / rail entity as it is (points, preset, junctions, ...) and the layers' origins. Equal text = the
## same answer (the ground aside: a new build or a sculpt stroke is checked again when the roads change or `recheck` is asked for).
static func signature(doc: Document) -> String:
	var h := 0
	var n := 0
	for id_: String in doc.entities:
		var e: Entity = doc.entities[id_]
		if e.kind == "road" or e.kind == "rail" or e.kind == "bridge" or (e.kind == "layer" and str(e.props.get("kind", "")) == "island"):
			h = hash([h, id_, e.parent, e.props.hash()])  # Dictionary.hash(): native, 600 roads with 11,000 points in a millisecond or two (the text form took 30 ms a frame)
			n += 1
	return "%d:%d" % [n, h] if n > 0 else ""


# --- window checks (RD-7) ------------------------------------------------------------------------

## A project with a world of its own (Europe) is checked on a WINDOW round the roads that changed (road_window.py), never as a whole: its ground is 4.3 GB.
static func use_window(doc: Document) -> bool:
	return not WorldBounds.of_doc(doc).is_vanilla()


## {id: {h: hash of the line's data, name}} of the roads and rails: what the last check has seen.
static func hashes(doc: Document) -> Dictionary:
	var out := {}
	for id_: String in doc.entities:
		var e: Entity = doc.entities[id_]
		if e.kind == "road" or e.kind == "rail":
			out[id_] = {"h": hash([e.parent, e.props.hash()]), "name": str(e.props.get("name", ""))}
	return out


## The roads / rails that are new or different since `known` (hashes()), plus those whose junctions name a line that was removed.
static func changed_ids(known: Dictionary, doc: Document) -> Array:
	var now := hashes(doc)
	var out: Array = []
	for id_: String in now:
		if not known.has(id_) or int(known[id_]["h"]) != int(now[id_]["h"]):
			out.append(id_)
	var gone := {}
	for id_: String in known:
		if not now.has(id_):
			gone[str(known[id_]["name"])] = true
	if not gone.is_empty():
		for id_: String in now:
			if out.has(id_):
				continue
			for j in (doc.get_entity(id_).props.get("junctions", []) as Array):
				if j is Dictionary and (j.get("to") is Dictionary) and gone.has(str(j["to"].get("road", ""))):
					out.append(id_)
					break
	return out


## This answer (of a window check of `seeds`) on top of the earlier answer `old`: the earlier rows of the seeds and of every entity this answer speaks of are replaced,
## the rest stay (the lines this window did not look at keep what they were last told).
func merged(old: RoadCheck, seeds: Array) -> RoadCheck:
	if old == null:
		return self
	var drop := {}
	for s in seeds:
		drop[str(s)] = true
	for i: Dictionary in issues:
		if str(i["entity"]) != "":
			drop[str(i["entity"])] = true
	var out := RoadCheck.new()
	out.key = key
	out.note = note
	out.window = window
	out.bore_roads = bore_roads
	out.roads = maxi(roads, old.roads)
	for i: Dictionary in old.issues:
		if not drop.has(str(i["entity"])):
			out.issues.append(i)
	out.issues.append_array(issues)
	for b: Dictionary in old.bores:  # RD-11: the bores of the roads this window did not look at stay
		if not bore_roads.has(str(b["road"])):
			out.bores.append(b)
	out.bores.append_array(bores)
	for i: Dictionary in out.issues:
		if str(i["entity"]) != "":
			if not out.by_entity.has(i["entity"]):
				out.by_entity[i["entity"]] = []
			(out.by_entity[i["entity"]] as Array).append(i)
		if not bool(i["also"]):
			if i["severity"] == "error":
				out.errors += 1
			else:
				out.warnings += 1
	out.ok = out.errors == 0
	return out


static func has_lines(doc: Document) -> bool:
	for id_: String in doc.entities:
		var k: String = (doc.entities[id_] as Entity).kind
		if k == "road" or k == "rail":
			return true
	return false


## {layer id: entities.json list} of the enabled island layers (unsaved state, JC3ProjLoader.layer_entities).
static func overlay(doc: Document) -> Dictionary:
	var out := {}
	for lid: String in doc.ids_of_kind("layer"):
		var p: Dictionary = doc.get_entity(lid).props
		if str(p.get("kind", "")) == "island" and bool(p.get("enabled", true)):
			out[lid] = JC3ProjLoader.layer_entities(doc, lid)
	return out


static func script_path() -> String:
	return Paths.workspace().path_join("tools/editor/road_check.py")


static func overlay_file() -> String:
	return Paths.workspace().path_join("build/road_check/overlay_%d.json" % OS.get_process_id())


static var last_output := ""  ## the script's last output (diagnosis when it gave no answer)


## Writes the document's state for the builder (main thread: it reads the document). The path, "" when it cannot be written.
static func write_overlay(doc: Document) -> String:
	var f := overlay_file()
	DirAccess.make_dir_recursive_absolute(f.get_base_dir())
	var fa := FileAccess.open(f, FileAccess.WRITE)
	if fa == null:
		return ""
	fa.store_string(JsonOut.dumps(overlay(doc)))
	fa.close()
	return f


## Runs the builder's check on an overlay file and waits for it (a thread of the map layer calls this; no document access). null when
## the script gave no answer.
static func run_file(project_dir: String, overlay_path: String, p_key: String = "", changed: Array = []) -> RoadCheck:
	var out: Array = []
	var py := Paths.python()
	var args: Array = ["-u", script_path(), project_dir, "--entities", overlay_path]
	if not changed.is_empty():  # RD-7: only these lines and the ones that touch them, on a window of the ground
		args = ["-u", Paths.workspace().path_join("tools/editor/road_window.py"), project_dir, "--entities", overlay_path, "--changed", ",".join(PackedStringArray(changed))]
	OS.execute(py, args, out, true)
	DirAccess.remove_absolute(overlay_path)
	last_output = "
".join(PackedStringArray(out.map(func(x) -> String: return str(x))))
	return parse("
".join(PackedStringArray(out.map(func(x) -> String: return str(x)))), p_key)


## write_overlay + run_file on the calling thread (the tests).
static func run_sync(project_dir: String, doc: Document, p_key: String = "", changed: Array = []) -> RoadCheck:
	var f := write_overlay(doc)
	return null if f == "" else run_file(project_dir, f, p_key, changed)
