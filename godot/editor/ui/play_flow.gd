class_name PlayFlow
extends RefCounted
## U1: pure helpers of the one-button Play flow (BuildPlay owns the state): paths, the job lists of the live and the restart branches,
## the one-line "restart needed" message from a `build.py plan --json` document, and small parsers. Static so the tests can call them.

const PLAN_REL := "work/u1_plan.json"  ## inside the build dir
const REASON_MAX := 110


## The merger's mod folder name of a project (tools/editor/naming.slug).
static func slug(s: String) -> String:
	var rx := RegEx.create_from_string("[^a-z0-9]+")
	var out := rx.sub(s.to_lower(), "_", true).lstrip("_").rstrip("_")
	if out == "":
		out = "x"
	out = out.substr(0, 32).rstrip("_")
	return "x" if out == "" else out


## Where the merger published the last install of the project: special-mods/<slug> next to the game (= what the game runs now).
static func installed_dir(project_name: String) -> String:
	return mod_dir(slug(project_name))


## The published folder of a mod ("" = the game this workspace lies in; tests pass a stand-in).
static func mod_dir(mod: String, game_dir: String = "") -> String:
	return (game_dir if game_dir != "" else Paths.game_dir()).path_join("special-mods").path_join(mod).simplify_path()


## The mods of the game's editor profile (what the merger puts into the game), in their order.
static func profile_mods(game_dir: String = "") -> Array:
	return mods_of((game_dir if game_dir != "" else Paths.game_dir()).path_join("special-mods/profiles/editor.json"))


## The mods of a profile file ([] = there is none, or it cannot be read).
static func mods_of(profile_json: String) -> Array:
	var prof = JSON.parse_string(FileAccess.get_file_as_string(profile_json)) if FileAccess.file_exists(profile_json) else null
	var mods = prof.get("mods") if prof is Dictionary else null
	return (mods as Array).filter(func(m: Variant) -> bool: return m is String) if mods is Array else []


static func plan_path(build_dir: String) -> String:
	return build_dir.path_join(PLAN_REL)


## RL-7: the arguments that tell `build.py plan` what the running game already holds from a live path (`--live PATH=SHA1`: the road graph LiveRoads
## loaded through `rl graph`): the plan then skips the reload command for those very bytes. `map` = the MapView ([] without live roads or a map).
static func live_plan_args(map, build_dir: String = "") -> Array:
	var ov = map.get("game_overlay") if map != null else null
	var out: Array = ov.roads.plan_args() if ov != null and ov.get("roads") != null else []
	if ov != null and ov.get("spawner") != null and build_dir != "":
		out.append_array(ov.spawner.plan_args(build_dir))  # LO blink fix: props locations the game already shows exactly
	if ov != null and ov.get("bake") != null and build_dir != "":
		out.append_array(ov.bake.plan_args(build_dir))  # the terrain patches the game already shows exactly
	return out


## The job that plans the live update (`build.py plan`). R2a: its `before` step asks what the game already holds from the live path (the road graph, the roads location files)
## and fills in the `--live` arguments (`before_plan`); the caller sets `after`.
static func plan_job(installed: String, build_dir: String, map) -> Dictionary:
	var job := BuildRunner.py_job("plan the live update", "tools/editor/build.py", ["plan", installed, build_dir, "--json", plan_path(build_dir), "--quiet"])
	job["before"] = before_plan(map, build_dir, job, job["args"], installed)
	return job


## R2a (RL doc 3.1): the `before` step of the live plan job: the roads location files the game already holds exactly are asked for (`rl status` -> the worker's `roads_held`), and the
## job's arguments become `base_args` + every `--live` the road service knows then (the graph, those files). The step always says ok: it never stops the flow. Invalid = no road service.
static func before_plan(map, build_dir: String, job: Dictionary, base_args: Array, installed := "") -> Callable:
	var ov = map.get("game_overlay") if map != null else null
	if ov == null or (ov.get("roads") == null and ov.get("spawner") == null and ov.get("bake") == null):
		return Callable()
	var ask: Array = []  # the services that ask the game, one after the other
	for s in ["roads", "bake"]:
		if ov.get(s) != null:
			ask.append(ov.get(s).ask_held)
	if ov.get("roads") != null and ov.get("bake") != null:
		ov.bake.before_new = ov.roads.take_deleted.bind(installed, build_dir)
	return func(done: Callable) -> void:
		_each(ask, build_dir, func() -> void:
			job["args"] = base_args + live_plan_args(map, build_dir)
			done.call(true, ""))


## Calls each `ask(build_dir, done)` once the one before it is done, then `then`.
static func _each(ask: Array, build_dir: String, then: Callable) -> void:
	if ask.is_empty():
		then.call()
		return
	(ask[0] as Callable).call(build_dir, func() -> void: _each(ask.slice(1), build_dir, then))


## RL-5c: the `before` step of every build job: the live road worker (LiveRoads) lets go of the road layer's ground files it memory-maps, because a
## build cannot replace a mapped file on Windows. An invalid Callable (no live roads service, or a map without one) = nothing to wait for.
static func before_build(map) -> Callable:
	var ov = map.get("game_overlay") if map != null else null
	if ov == null or ov.get("bake") == null:
		return ov.roads.release if ov != null and ov.get("roads") != null else Callable()
	return ov.release_build


## Reads the plan document written by `build.py plan --json`; {} when missing / invalid.
static func read_plan(path: String) -> Dictionary:
	if not FileAccess.file_exists(path):
		return {}
	var v = JSON.parse_string(FileAccess.get_file_as_string(path))
	return v if v is Dictionary and v.get("format", "") == "jc3-sync-plan" else {}


## "Restart needed for 3 files (global/revolution.stringlookup, ...): regions / provinces ... load at world start." One line, "" = live.
static func restart_message(plan: Dictionary) -> String:
	var rs: Array = plan.get("restart", [])
	if rs.is_empty():
		return ""
	var files := PackedStringArray()
	for r: Dictionary in rs:
		if files.size() < 2:
			files.append(str(r.get("path", "?")).get_file())
	var why := str((rs[0] as Dictionary).get("reason", ""))
	var cut := why.find(" (")
	if cut > 20:
		why = why.substr(0, cut)
	if why.length() > REASON_MAX:
		why = why.substr(0, REASON_MAX - 3) + "..."
	var more := "" if rs.size() <= files.size() else " and %d more" % (rs.size() - files.size())
	return "Restart needed for %d file%s (%s%s): %s." % [rs.size(), "" if rs.size() == 1 else "s", ", ".join(files), more, why]


## What a live sync leaves for the next game start (plan["later"]: paths that only a restart applies): "After the next game start: the in-game map,
## the far view of buildings". "" = nothing waits.
static func later_message(plan: Dictionary) -> String:
	var words: Array = []
	for p in plan.get("later", []):
		var path := str(p)
		var w := path.get_file()
		if path.begins_with("textures/ui/"):
			w = "the in-game map"
		elif path.begins_with("global/landmarks_gen"):
			w = "the far view of buildings"
		if not words.has(w):
			words.append(w)
	return "" if words.is_empty() else "After the next game start: " + ", ".join(words)


## Number of link commands of one phase ("reload" | "after_finish") of a plan.
static func phase_count(plan: Dictionary, phase: String) -> int:
	var n := 0
	for c: Dictionary in plan.get("commands", []):
		if str(c.get("phase", "reload")) == phase:
			n += 1
	return n


const PREFS_FILE := "user://play_prefs.cfg"


## What to do when a sync needs a game restart: "ask" (a dialog, the default), "always" (restart without asking) or "never" (just offer the button).
static func restart_choice(file: String = PREFS_FILE) -> String:
	var cfg := ConfigFile.new()
	if cfg.load(file) != OK:
		return "ask"
	var c := str(cfg.get_value("play", "restart_choice", "ask"))
	return c if c in ["ask", "always", "never"] else "ask"


static func set_restart_choice(choice: String, file: String = PREFS_FILE) -> void:
	var cfg := ConfigFile.new()
	cfg.load(file)
	cfg.set_value("play", "restart_choice", choice if choice in ["ask", "always", "never"] else "ask")
	cfg.save(file)


## Where Play puts the player for an entity: a road / rail / sea lane ... its FIRST POINT looking along the line, a region / province the
## centroid of its border, anything else its own position and facing; never the origin of its layer (a curve's own `pos` is the layer
## corner, often in the sea). {pos, heading (compass degrees, 0 = north, 90 = east), what} or {} when the entity has no place.
static func target_of(doc: Document, id: String, view_centre: Vector2 = Vector2(INF, INF)) -> Dictionary:
	var e: Entity = doc.get_entity(id)
	if e == null or e.kind == "layer":
		return {}
	var pts := Curves.world_points(doc, id)
	if Curves.is_curve(doc, id):
		var k := nearest_point(pts, view_centre) if is_finite(view_centre.x) else 0  # the point of the line nearest to where the map is looking
		var nxt := k + 1 if k + 1 < pts.size() else k - 1
		var d: Vector2 = pts[nxt] - pts[k] if nxt >= k else pts[k] - pts[nxt]
		return {"pos": pts[k], "heading": snappedf(rad_to_deg(atan2(d.x, -d.y)), 0.1),
			"what": "%s of the selected %s %s" % ["the first point" if k == 0 and not is_finite(view_centre.x) else "point %d" % (k + 1), e.kind, doc.display_name(id)]}
	if Curves.is_polygon(doc, id):
		return {"pos": polygon_centroid(pts), "heading": 0.0, "what": "the centre of the selected %s %s" % [e.kind, doc.display_name(id)]}
	if doc.has_pos(id):
		var xf: Array = doc.world_xf(id)
		# the player stands in front of it (south of it, so inside a house never) and looks at it: the game camera shows what you work on
		var back := clampf(float(GameFollow.KIND_RADIUS.get(e.kind, GameFollow.DEFAULT_RADIUS)) * 1.5, 8.0, 60.0)
		return {"pos": (xf[0] as Vector2) + Vector2(0.0, back), "heading": 0.0, "what": "selected %s (%d m south of it, facing it)" % [doc.display_name(id), int(back)]}
	return {}


## Index of the point of `pts` nearest to `to`.
static func nearest_point(pts: PackedVector2Array, to: Vector2) -> int:
	var best := 0
	var best_d := INF
	for i in pts.size():
		var d := pts[i].distance_squared_to(to)
		if d < best_d:
			best_d = d
			best = i
	return best


## Area centroid of a polygon (the vertex mean for a degenerate one).
static func polygon_centroid(pts: PackedVector2Array) -> Vector2:
	var a := 0.0
	var c := Vector2.ZERO
	for i in pts.size():
		var p := pts[i]
		var q := pts[(i + 1) % pts.size()]
		var cr := p.x * q.y - q.x * p.y
		a += cr
		c += (p + q) * cr
	if absf(a) < 1e-6:
		var m := Vector2.ZERO
		for p in pts:
			m += p
		return m / maxf(pts.size(), 1)
	return c / (3.0 * a)


## `new_project.py ground` output -> metres above sea, -1 (unknown).
static func parse_ground(lines: PackedStringArray) -> float:
	return float(parse_ground_answer(lines)["m"])


## `new_project.py ground` output -> {m: metres above sea (-1 unknown), src: baked | source | lod9 | ghf | "" (not told)}.
static func parse_ground_answer(lines: PackedStringArray) -> Dictionary:
	var rx := RegEx.create_from_string("GROUND (-?[0-9.]+)(?: (\\w+))?")
	for l in lines:
		var m := rx.search(l)
		if m:
			return {"m": float(m.get_string(1)), "src": m.get_string(2)}
	return {"m": -1.0, "src": ""}


## The game's `ground X Z` reply -> {m, src}: y is a world height (sea = 1024), src "ray" (the real terrain collision) or "ghf"
## (coarse: no collision streamed there). {m: -1, src: ""} for no answer.
static func ground_from_link(reply: Dictionary) -> Dictionary:
	var pts = reply.get("points")
	if reply.get("ok", false) and pts is Array and not pts.is_empty() and (pts[0] as Dictionary).has("y"):
		return {"m": maxf(float((pts[0] as Dictionary)["y"]) - 1024.0, 0.0), "src": str((pts[0] as Dictionary).get("src", "ghf"))}
	return {"m": -1.0, "src": ""}


## Extra height (m) added to a ground answer that is only coarse (64 m heightfield nodes: tens of m off in hilly towns), so the player
## is dropped onto the ground and never into it. Exact sources (baked, source, lod9, ray) get none.
const COARSE_MARGIN_M := 12.0


## The ground Play puts the player on, from the sources it asked, best first: our own island's heightmap (baked / source: what the
## build makes, pads and roads included) > the game's collision ray > the vanilla LOD 9 patch > the coarse game heightfield > the coarse
## offline heightfield (`offline_m`, VanillaLand; -1 = none). Returns {m (with COARSE_MARGIN_M where coarse; -1 = unknown), src}.
static func choose_ground(link: Dictionary, py: Dictionary, offline_m: float = -1.0) -> Dictionary:
	var pm: float = float(py.get("m", -1.0))
	var psrc: String = str(py.get("src", ""))
	var lm: float = float(link.get("m", -1.0))
	var lsrc: String = str(link.get("src", ""))
	if pm >= 0.0 and (psrc == "baked" or psrc == "source"):
		return {"m": pm, "src": psrc}
	if lm >= 0.0 and lsrc == "ray":
		return {"m": lm, "src": "ray"}
	if pm >= 0.0 and (psrc == "lod9" or psrc == ""):  # "" = an older answer without a source: take it as it is
		return {"m": pm, "src": psrc if psrc != "" else "py"}
	if lm >= 0.0:
		return {"m": lm + COARSE_MARGIN_M, "src": "ghf (game)"}
	if pm >= 0.0:
		return {"m": pm + COARSE_MARGIN_M, "src": "ghf"}
	if offline_m >= 0.0:
		return {"m": offline_m + COARSE_MARGIN_M, "src": "ghf (offline)"}
	return {"m": -1.0, "src": ""}


## The jobs that bring a build live into the running game, after the plan said no restart is needed:
## install --live, the plan's link commands (waits for the reloads), finish-live (deferred removals), the after-finish reloads.
static func live_jobs(build_dir: String, plan: Dictionary) -> Array:
	var jobs: Array = []
	if int((plan.get("summary", {}) as Dictionary).get("changed", 1)) == 0:
		return jobs
	jobs.append(BuildRunner.py_job("install --live", "tools/editor/build.py", ["install", build_dir, "--live"]))
	var pp := plan_path(build_dir)
	if phase_count(plan, "reload") > 0:
		jobs.append(BuildRunner.py_job("reload in the running game", "tools/game_link.py", ["sync", pp, "--phase", "reload"]))
	if not (plan.get("deferred", []) as Array).is_empty():
		jobs.append(BuildRunner.py_job("finish-live (remove deleted files)", "tools/editor/build.py", ["finish-live"]))
	if phase_count(plan, "after_finish") > 0:
		jobs.append(BuildRunner.py_job("reload after removals", "tools/game_link.py", ["sync", pp, "--phase", "after_finish"]))
	return jobs


## Restart branch: stop the game (if it runs), normal install, start, teleport. `tp` = BuildRunner.tp_args(...).
static func restart_jobs(build_dir: String, tp: Array, what: String) -> Array:
	return [BuildRunner.py_job("stop the game", "tools/game.py", ["stop"]),
		BuildRunner.py_job("install", "tools/editor/build.py", ["install", build_dir]),
		BuildRunner.py_job("start the game", "tools/game.py", ["start"]),
		BuildRunner.py_job("teleport to " + what, "tools/game.py", ["tp"] + tp)]


## Cold branch (game closed): install, start, teleport.
static func cold_jobs(build_dir: String, tp: Array, what: String) -> Array:
	return [BuildRunner.py_job("install", "tools/editor/build.py", ["install", build_dir]),
		BuildRunner.py_job("start the game", "tools/game.py", ["start"]),
		BuildRunner.py_job("teleport to " + what, "tools/game.py", ["tp"] + tp)]


## A quiet, soft job: output kept for the `after` callback, never fails the chain.
static func probe_job(title: String, script: String, args: Array, after: Callable) -> Dictionary:
	var j := BuildRunner.py_job(title, script, args)
	j["soft"] = true
	j["quiet"] = true
	j["after"] = after
	return j


## Names of OTHER mods in the game's editor profile that cover cells of `cells` ("12_XX_ZZ"): two islands on one spot. The cells of a mod
## come from the manifest of the build it was published from (mod.json "build"), else the origin in its description.
static func conflicting_mods(project_name: String, cells: Array, game_dir: String = "") -> Array:
	var out: Array = []
	var me := slug(project_name)
	for m: String in profile_mods(game_dir):
		if m == me:
			continue
		for c in mod_cells(mod_dir(m, game_dir)):
			if cells.has(c):
				out.append(m)
				break
	return out


static func mod_cells(mod_dir: String) -> Array:
	var mp := mod_dir.path_join("mod.json")
	if not FileAccess.file_exists(mp):
		return []
	var mj = JSON.parse_string(FileAccess.get_file_as_string(mp))
	if not (mj is Dictionary):
		return []
	var bm := BuildRunner.workspace().path_join(str(mj.get("build", ""))).path_join("manifest.json")
	if FileAccess.file_exists(bm):
		var man = JSON.parse_string(FileAccess.get_file_as_string(bm))
		if man is Dictionary and man.get("cells") is Array:
			return man["cells"]
	var m := RegEx.create_from_string("cell (12_\\d+_\\d+)").search(str(mj.get("description", "")))
	return [m.get_string(1)] if m else []
