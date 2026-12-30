class_name LiveBake
extends Node
## The finished patches of the live terrain (docs/research/LT_live_terrain.md §7 "Live bake"). The quick rounds (LiveTerrain, LiveRoads, the game's 3D
## sculpt) show an edit at once but not exactly as the build writes it: LOD 9 only, no ground material after a height edit, no plants, no far terrain.
## Once the edits pause (IDLE_MS), this service has the build's own terrain writer make every patch the edits reach, from the live state, and the
## game puts them in place of what it shows, all at once and without a gap. The settle then writes the same bytes, so nothing changes on screen when
## its files arrive: the sync plan leaves the patches out that the game shows already (`plan_args`).
##
## One cycle: `s3d bake list` (what the game shows: finished patches by their file's sha1, live meshes, the number of its last edit) -> the live worker's
## `bake_inputs` (the live heightmap, paint, road sites and 3D sculpt log as files) -> `bake` requests to a process of its own (tools/re/lt_bake.py serve,
## in slices, the near patches first) -> each slice's file to the game as `s3d bake seq=SEQ FILE veg=VEG` (a patch edited since SEQ is left out) -> the
## live worker's `baked` (the quick rounds go on from those patches). The strokes the live roads need in the game's own sculpt go to it first (`show_roads`). An edit made meanwhile ends the cycle after the running slice; the next one
## carries what is left. The process closes the build's files before a build replaces them (`release`, PlayFlow.before_build).
##
## The sea's waves and the shadow the terrain casts come from maps of the ground, not from the ground itself: a cycle also has them made again (MAPS:
## the `water` and `horizon` ops) and gives them to the game (`world water DIR`, `world horizon DIR`), so a new sandbar lies in a coast's water and not
## in the open sea's, and a new hill throws its shadow.
##
## The writer may refuse a shape (`refused`): LiveSculpt3d takes the stroke back that made it.

signal refused(patches: Array)  ## [{lod, x, z, why}]: the terrain files cannot hold these patches as they are now
signal finished  ## a cycle is over
signal took(patches: Array)  ## the game shows these finished patches now ([{lod, x, z, ...}]), made of the project as it is (not sent when it was edited meanwhile)

const IDLE_MS := 250  ## no edit for this long: the finished patches are made
const SLICE_MS := 250  ## a slice ends after the patch that passes this
const LIST_TIMEOUT_MS := 5000
const SWAP_TIMEOUT_MS := 15000
const UNKNOWN := "?"
const MAPS := ["water", "horizon"]  ## the worker's ops for the maps of the ground; the game takes each with `world <op> DIR`

var lt: LiveTerrain
var worker  ## duck: request(req, cb), poll(), stop(); null = a LiveTerrainWorker of lt_bake.py made on the first cycle
var log_file := Callable()  ## (layer id) -> path of the layer's 3D sculpt log as it is now, "" = it has none (LiveSculpt3d sets it)
var show_roads := Callable()  ## (path, done): the strokes the live roads need in the game's own sculpt; done.call(true) = it meshed patches for them (LiveSculpt3d.show_roads)
var entries: Dictionary = {}  ## Vector3i(lod, x, z) -> the worker's patch entry of the finished patch the game took last
var why := ""  ## why the last cycle made nothing ("" = it ran)
var cycles := 0  ## cycles finished since the editor started
var swapped := 0  ## finished patches the game took
var last_ms := 0  ## the last cycle, from the first request to the last swap
var maps: Dictionary = {}  ## op of MAPS -> the id of the maps the game took last

var _held: Dictionary = {}  # game path -> sha1: the new build's patches the game shows already (ask_held)
var _want := false
var _due := 0
var _busy := false
var _t0 := 0
var _seq := 0
var _shown: Dictionary = {}  # Vector3i -> sha1: `s3d bake list` "baked"
var before_new := Callable()  ## (done) before a build's new patches go in (`ask_held`): what must be out of the game by then (LiveRoads.take_deleted); set by PlayFlow.before_plan
var _live: Dictionary = {}  # Vector3i -> true: "live"
var _inputs: Dictionary = {}
var _log := ""
var _off := ""  # the game cannot do it (an older mod, live terrain switched off): not asked again in this session
var _no_maps: Dictionary = {}  # op of MAPS -> why these wait for the build (an older mod, a build without them)
var _slices: Array = []  # the two terrain shadow maps the game holds (`s3d bake list` "horizon"; [] = an older mod)


func setup(p_lt: LiveTerrain) -> void:
	lt = p_lt
	lt.bake = self
	lt.synced.connect(_on_synced)


func _process(_delta: float) -> void:
	tick(lt._now())


func _exit_tree() -> void:
	if worker != null and worker.has_method("stop"):
		worker.stop()


## The live state changed (a round is over, a 3D stroke, an undo): its finished patches are wanted.
func want() -> void:
	_want = true
	_due = lt._now() + IDLE_MS


## A cycle runs or is wanted: the settle waits for it, so what its files bring is already on screen.
func busy() -> bool:
	return _busy or (_want and _possible())


func tick(now: int) -> void:
	if worker != null:
		worker.poll()
	if _want and not _busy and now >= _due and _possible() and lt.is_quiet():
		_begin(now)


func _possible() -> bool:
	return _off == "" and lt.enabled and lt._link_up() and not lt.blocked() and not lt.held() and (not lt.installed.is_valid() or bool(lt.installed.call()))


func _build_dir() -> String:
	return EditorContext.build_dir_of(lt.ctx.doc.meta.get("project", {}))


# --- a cycle ---------------------------------------------------------------------------------

func _begin(now: int) -> void:
	_want = false
	var layer := Placement.live_island(lt.ctx.doc)  # (the worker keeps the layer it is bound to, the one of the roads edited live)
	if layer == "" or _build_dir() == "":
		return
	_busy = true
	_t0 = now
	why = ""
	lt.link.request("s3d bake list", _on_list.bind(layer), LIST_TIMEOUT_MS)


func _on_list(r: Dictionary, layer: String) -> void:
	if not _adopt_list(r):
		_end()
		return
	_log = str(log_file.call(layer)) if log_file.is_valid() else ""
	var req := {"op": "bake_inputs", "build": _build_dir(), "layer": layer, "out": lt.out_path()}
	if _log != "":
		req["log"] = _log
	lt.ensure_worker()
	lt.worker.request(req, _on_inputs)


## `s3d bake list` -> _shown, _live, _seq; false = the game cannot say (then why it cannot, for this session, unless it is only the link).
func _adopt_list(r: Dictionary) -> bool:
	if not bool(r.get("ok", false)):
		why = str(r.get("error", "?"))
		if not LiveSculpt3d.link_failed(why):
			_off = why
			SessionLog.trace("terrain", "finished patches: the game does not take them (%s)" % why.left(160))
		return false
	_seq = int(r.get("seq", 0))
	_shown.clear()
	_live.clear()
	for p: Array in r.get("baked", []):
		_shown[Vector3i(int(p[0]), int(p[1]), int(p[2]))] = str(p[3])
	for p: Array in r.get("live", []):
		_live[Vector3i(int(p[0]), int(p[1]), int(p[2]))] = true
	_slices = (r.get("horizon", []) as Array).map(func(k: Variant) -> int: return int(k))
	return true


func _on_inputs(r: Dictionary) -> void:
	if _log != "":
		lt._drop_file(_log)
	if not (r.get("inputs") is Dictionary):
		why = str(r.get("settle", r.get("error", "?")))
		SessionLog.trace("terrain", "finished patches: none (%s)" % why.left(160))
		_end()
		return
	_inputs = r["inputs"]
	if show_roads.is_valid() and r.get("roads") != null:
		show_roads.call(str(r["roads"]), _on_roads_shown)
	else:
		_make_maps(0)


## The game's own meshes have the roads' ground as well. The patches made for it just now count as edited after the list: a new one, so this cycle finishes them.
func _on_roads_shown(meshed: bool) -> void:
	if not meshed:
		_make_maps(0)
		return
	lt.link.request("s3d bake list", func(r: Dictionary) -> void:
		if _adopt_list(r):
			_make_maps(0)
		else:
			_end(), LIST_TIMEOUT_MS)


## The maps of the ground as it is now, MAPS[i] and on; then the patches.
func _make_maps(i: int) -> void:
	if i >= MAPS.size():
		_next(1)
		return
	var op: String = MAPS[i]
	if _no_maps.has(op) or (op == "horizon" and _slices.is_empty()):
		_make_maps(i + 1)
		return
	_ensure_worker()
	var req := {"op": op, "build": _inputs["dir"], "roots": lt.roots(), "out": lt.out_path(), "inputs": _inputs, "shown": maps.get(op, UNKNOWN)}
	if op == "horizon":
		req["slices"] = _slices
	worker.request(req, _on_maps.bind(i))


## They go to the game when it shows others.
func _on_maps(r: Dictionary, i: int) -> void:
	var op: String = MAPS[i]
	if not bool(r.get("ok", false)) or str(r.get("why", "")) != "":
		_no_maps[op] = str(r.get("why", r.get("error", "?")))
		SessionLog.trace("terrain", "%s maps: they wait for the build (%s)" % [op, str(_no_maps[op]).left(200)])
	elif r.get("dir") != null:
		lt.link.request("world %s %s" % [op, str(r["dir"])], _on_maps_shown.bind(i, str(r["id"])), LIST_TIMEOUT_MS)
		return
	_make_maps(i + 1)


func _on_maps_shown(rep: Dictionary, i: int, id: String) -> void:
	var op: String = MAPS[i]
	if bool(rep.get("ok", false)):
		maps[op] = id
	else:
		var said := str(rep.get("error", "?"))
		maps.erase(op)
		if not LiveSculpt3d.link_failed(said):
			_no_maps[op] = said
		SessionLog.trace("terrain", "%s maps: the game did not take them (%s)" % [op, said.left(200)])
	_make_maps(i + 1)


func _slice() -> void:
	var shown: Array = []
	for k: Vector3i in entries:
		if _shown.get(k, "") == str(entries[k]["sha1"]):
			shown.append(entries[k])
	_ensure_worker()
	worker.request({"op": "bake", "build": _inputs["dir"], "roots": lt.roots(), "out": lt.out_path(), "stroke": lt.next_stroke(),
		"budget_ms": SLICE_MS, "inputs": _inputs, "shown": shown, "live": _live_rows()}, _on_slice)


func _live_rows() -> Array:
	return _live.keys().map(func(k: Vector3i) -> Array: return [k.x, k.y, k.z])


func _ensure_worker() -> void:
	if worker == null:
		var w := LiveTerrainWorker.new()
		w.script_path = Paths.workspace().path_join("tools/re/lt_bake.py")
		worker = w


func _on_slice(r: Dictionary) -> void:
	if not bool(r.get("ok", false)):
		why = str(r.get("error", "?"))
		SessionLog.trace("terrain", "finished patches failed: %s" % why.left(300))
		_end()
		return
	if not (r["refused"] as Array).is_empty() and not _want:  # (an edit since: these were made without it; the next cycle says it again)
		refused.emit(r["refused"])
	if r.get("container") == null:
		_next(int(r["left"]))
		return
	_send_slice(r, _on_swapped)


func _send_slice(r: Dictionary, cb: Callable) -> void:
	var veg := " veg=" + str(r["veg"]) if r.get("veg") != null else ""
	lt.link.request("s3d bake seq=%d %s%s" % [_seq, str(r["container"]), veg], cb.bind(r), SWAP_TIMEOUT_MS)


## What the game took of a slice (all of it in one frame), but for the patches edited since the list ("skipped": their next cycle brings them); null = it
## refused the slice (`why`). The live worker goes on from them.
func _taken(rep: Dictionary, r: Dictionary) -> Variant:
	lt._drop_file(str(r["container"]))
	if r.get("veg") != null:
		lt._drop_file(str(r["veg"]))
	if not bool(rep.get("ok", false)):
		why = str(rep.get("why", rep.get("error", "?")))
		SessionLog.trace("terrain", "finished patches refused by the game: %s" % why.left(200))
		return null
	var skipped := {}
	for p: Array in rep.get("skipped", []):
		skipped[Vector3i(int(p[0]), int(p[1]), int(p[2]))] = true
	var taken: Array = []
	for p: Dictionary in r["patches"]:
		var k := Vector3i(int(p["lod"]), int(p["x"]), int(p["z"]))
		if skipped.has(k):
			continue
		p["id"] = int(_inputs.get("id", 0))
		entries[k] = p
		_shown[k] = str(p["sha1"])
		_live.erase(k)
		taken.append(p)
	swapped += taken.size()
	lt.veg_done(lt.patch_rects(taken.filter(func(p: Dictionary) -> bool: return int(p["lod"]) == 9).map(func(p: Dictionary) -> Vector2i: return Vector2i(int(p["x"]), int(p["z"])))))
	lt.forget_on_sync("s3d bake clear")
	SessionLog.trace("terrain", "finished patches: %d in the game%s, %d to go" % [taken.size(), "" if skipped.is_empty() else " (%d edited since)" % skipped.size(), int(r.get("left", 0))])
	_tell_worker(taken)
	if lt.is_quiet() and not _want:
		took.emit(taken)
	if not skipped.is_empty():
		want()
	return taken


func _on_swapped(rep: Dictionary, r: Dictionary) -> void:
	if _taken(rep, r) == null:
		_end()
	else:
		_next(int(r["left"]))


## The quick rounds move the vertices the game holds: the live worker goes on from these files.
func _tell_worker(patches: Array) -> void:
	var by_id := {}
	for p: Dictionary in patches:
		if not by_id.has(p["id"]):
			by_id[p["id"]] = []
		(by_id[p["id"]] as Array).append({"lod": p["lod"], "x": p["x"], "z": p["z"], "path": p["path"]})
	for id in by_id:
		lt.ensure_worker()
		lt.worker.request({"op": "baked", "id": id, "patches": by_id[id]}, Callable())


func _next(left: int) -> void:
	if left > 0 and not _want and _possible():
		_slice()
		return
	if left > 0:
		want()  # (the process keeps the queue: the next cycle goes on with it)
	_end()


func _end() -> void:
	_busy = false
	cycles += 1
	last_ms = lt._now() - _t0
	finished.emit()
	if lt.last.get("painted", false):
		lt.changed.emit()  # (its chip said the ground follows)


# --- sessions, builds ------------------------------------------------------------------------

## A (re)connected game: the live worker starts from the game's files again, so finished patches the game still shows (the same game, a new link) go back
## to them; what differs from the files is sent again right after, and finished again.
func new_session() -> void:
	_off = ""
	_no_maps.clear()
	maps.clear()
	entries.clear()
	if not lt._link_up():
		return
	lt.link.request("s3d bake list", func(r: Dictionary) -> void:
		if not _adopt_list(r):
			return
		for k: Vector3i in _shown:
			lt.link.request("s3d revert %d %d %d" % [k.x, k.y, k.z], Callable(), LIST_TIMEOUT_MS)
		if not _shown.is_empty():
			want(), LIST_TIMEOUT_MS)


## The game's files are what was live when the build began: nothing it shows is ahead of them any more (`s3d bake clear` went out with the sync). What was
## edited since is live again: its rounds want their finished patches.
func _on_synced() -> void:
	entries.clear()
	_no_maps.clear()
	maps.clear()
	_held = {}


## Before a build of the project (PlayFlow.before_build): the process ends its slice and closes the build's files. `done(ok, why)`.
func release(done: Callable) -> void:
	if worker == null:
		done.call(true, "")
		return
	worker.request({"op": "release"}, func(_r: Dictionary) -> void: done.call(true, ""))


## After a build, before the sync plan: which of its patches does the game show already? The other patches it has loaded and the build changed (a new
## road's bed and asphalt: the live state has none) go in as finished ones now, so that nothing on screen reloads. `done()` once, always.
func ask_held(build_dir: String, done: Callable) -> void:
	_held = {}
	if _off != "" or not lt._link_up():
		done.call()
		return
	lt.link.request("s3d bake list", func(r: Dictionary) -> void:
		if not _adopt_list(r):
			done.call()
			return
		var shown: Array = []
		for k: Vector3i in entries:
			if _shown.get(k, "") == str(entries[k]["sha1"]):
				shown.append(entries[k])
		lt.link.request("lt loaded", func(l: Dictionary) -> void:
			var req := {"op": "held", "build": build_dir, "shown": shown}
			if bool(l.get("ok", false)):  # (an older mod cannot say: those patches reload)
				req.merge({"loaded": l["patches"], "live": _live_rows(), "roots": lt.roots(), "out": lt.out_path(), "stroke": lt.next_stroke()})
			elif shown.is_empty():
				done.call()
				return
			_ensure_worker()
			worker.request(req, func(h: Dictionary) -> void:
				_held = h["live"] if h.get("live") is Dictionary else {}
				if not bool(h.get("ok", false)):
					why = str(h.get("error", "?"))
					SessionLog.trace("terrain", "the settle loads every patch again: %s" % why.left(300))
					lt.message.emit("The terrain reloads once for this update (%s)" % why.left(120))
				var slices: Array = h.get("slices", [])
				if slices.is_empty() or not before_new.is_valid():
					_put_new(slices, done)
				else:
					before_new.call(_put_new.bind(slices, done))), LIST_TIMEOUT_MS), LIST_TIMEOUT_MS)


## The new build's patches (`held`, "slices"), one slice after the other; one the game does not take is reloaded by the sync.
func _put_new(slices: Array, done: Callable) -> void:
	if slices.is_empty():
		done.call()
		return
	_send_slice(slices[0], func(rep: Dictionary, r: Dictionary) -> void:
		var taken: Variant = _taken(rep, r)
		for p: Dictionary in taken if taken != null else []:
			_held[str(p["file"])] = str(p["sha1"])
		_put_new(slices.slice(1), done))


## `build.py plan --live-files FILE`: {game path: sha1} of those patches. The plan then leaves them alone, and has the game forget the finished patches
## it keeps for areas not loaded now (`s3d bake clear`: the new files hold them) before it reloads the others. [] = the game took none.
func plan_args(build_dir: String) -> Array:
	if entries.is_empty() and _held.is_empty():
		return []
	var path := build_dir.path_join("work/plan/live_patches.json")
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	var f := FileAccess.open(path, FileAccess.WRITE)
	if f == null:
		return []
	f.store_string(JSON.stringify(_held))
	f.close()
	return ["--live-files", path]
