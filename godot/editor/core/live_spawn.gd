class_name LiveSpawn
extends Node
## LO (docs/research/LO_live_objects.md, docs/live-spawn.md): a prop placed in the editor (the map, the in-game place tool, paste) stands
## in the running game at once as a real object of the location the build will write it into: created by the engine's own location
## code, owned by that location, streamed out and back in with it. When a prop entity is added (or its model / prefab settings change)
## while the game link is up and the last build has no object for it:
##   1. its model (asset + the props that make the model: model_key) gets ONE bundle per editor session: tools/editor/live_ee.py writes
##      editor/live/p<project hash>/<hash>.ee into the dropzone (~0.5 s, on a thread) with instance ids (user-data word 1);
##   2. `lo add <location> <bundle> <matrix> inst keep tag=<entity id>`: the DLL loads the bundle once (CEntityResourceLoader, ~0.1 s), gives
##      this copy its own user-data word (the engine's GetNextUniqueObjectUserData + FixProperties) and creates it into the loaded location;
##      every further placement of the same model is another `lo add` of the same bundle (no file, no new load). `keep` registers it: the
##      DLL creates it again whenever its location streams in again (same keys, the last live-moved pose), until a build has it;
##   3. the reply's user-data word gives the record its keys (objects.json shape, 16 hex digits) -> ctx.objects.set_live(), so live move,
##      pick, hide and the gizmos address exactly this copy.
## Removing the entity removes its copy (`lo rm tag=`); a Play / Install / settle installs the location with the entity and reloads it (the DLL
## forgets the registry of a reloaded location): after_sync then drops the live records of what the build has and re-adds what it lacks. Every
## add, move and removal marks the auto-settle, so what is placed goes into the game's files without a Play (persistent across a restart).
## Not live: entities with `location_grid` (their location may not exist yet): they wait for the settle / Play.

signal message(text: String)
signal spawned(id: String)  ## the entity's copy stands in the game (its live record is set)

## `lo add` waits for the first load of a model's bundle (the DLL gives it 20 s: right after a teleport the streamer is busy, a light took 13 s)
const ADD_TIMEOUT_MS := 45000
const KINDS := ["prop", "light", "decal", "ao_volume", "effect", "speaker"]  ## = steps/props.py: what the props step builds (live_ee.py spec_object)
const POSE := ["name", "pos", "yaw", "pitch", "tilt", "roll", "ground", "location", "location_grid", "origin", "parent",
	"near_distance", "far_distance", "persistent"]  ## = live_ee.py POSE: props that do not change the placed model

var ctx: EditorContext
var live: LiveObjects
var enabled := true
var dropzone := ""  ## where live_ee.py writes bundles ("" = the game's dropzone; tests use a temp folder)
var req_of: Dictionary = {}  ## entity id -> its copy's user-data word (> 0; 0 = waiting for its model's bundle or the add reply)
var _model_of: Dictionary = {}  # entity id -> model key it was added with
var _pose: Dictionary = {}  # entity id -> Transform3D its copy was added at
var _models: Dictionary = {}  # model key -> {"path", "state": "write" | "ready" | "failed", "res", "waiting": [entity ids]}
var _pid := -1
var _threads: Array = []
var _added: Dictionary = {}  # entity ids added during the current call, added to the game once it is over (_spawn_added)
var _title_of: Dictionary = {}  # layer id | location prop -> location title (entities without location_grid; live_ee.py --where)
var _where: Dictionary = {}  # entity id -> location title of a location_grid entity (live_ee.py --where: the builder's own bucket rule)
var _where_wait: Dictionary = {}  # location_grid entities waiting for their title (one live_ee.py --where per batch)
var _rows_due := false  # a live copy was placed / moved: its location's index row may have to grow (one live_ee.py --where run)
var _where_busy := false
var _row_sent: Dictionary = {}  # title -> the `world locbox` line last sent (the row the next build writes for the live objects)
var _snap: Dictionary = {}  # blink fix: objects.json's records as they were when the running build began (begin_build)
var _rekey: Dictionary = {}  # blink fix: entity id -> [old live key, new built key, ...] of the copies whose location the sync does not reload


func setup(p_ctx: EditorContext, p_live: LiveObjects) -> void:
	ctx = p_ctx
	live = p_live
	ctx.doc.bus.entity_added.connect(_on_added)
	ctx.doc.bus.entity_removed.connect(_on_removed)
	ctx.doc.bus.entity_changed.connect(_on_changed)
	if ctx.link != null:
		ctx.link.event_received.connect(_on_event)
		ctx.link.link_state.connect(_on_link_state)


func set_enabled(on: bool) -> void:
	enabled = on


## The props that make the placed model (everything but the pose), as a stable string: one bundle per distinct value. A light's `pitch` is its
## beam (a setting), not the frame.
static func model_key(props: Dictionary) -> String:
	var light := str(props.get("kind", "")) == "light"
	var keys: Array = props.keys().filter(func(k) -> bool: return not str(k) in POSE or (light and str(k) == "pitch"))
	keys.sort()
	var d := {}
	for k in keys:
		d[k] = props[k]
	return JSON.stringify(d, "", true)


## The props live_ee.py builds the entity from: its props, plus `kind` for other kinds than prop.
func spec_props(id: String) -> Dictionary:
	var e: Entity = ctx.doc.get_entity(id)
	var p: Dictionary = e.props.duplicate(true)
	if e.kind != "prop":
		p["kind"] = e.kind
	return standing(p)


## A chaos object on the ground stands on its vanilla ground in the build (a speaker's lead model is its horn, 8 m up its pole): its live copy
## is made the same way (objects_place "stand"). One placed at a world height is not lifted, so it is another bundle.
static func standing(props: Dictionary) -> Dictionary:
	var c: Variant = props.get("chaos")
	if c is Dictionary and not (c as Dictionary).is_empty() and bool(props.get("ground", true)):
		props["stand"] = true
	return props


## How many models (bundles) this editor session has written.
func slots_used() -> int:
	return _models.values().filter(func(m: Dictionary) -> bool: return str(m["state"]) == "ready").size()


## The VFS path of a model's bundle: editor/live/p<project name hash>/<model key hash>.ee (one per model key).
func bundle_path(key: String) -> String:
	return "%s/%s.ee" % [bundle_folder(ctx.doc), key.sha1_text().left(16)]


## The VFS folder of the live bundles of `doc`'s project (props here, new roads in LiveRoads).
static func bundle_folder(doc: Document) -> String:
	var proj := str((doc.meta.get("project", {}) as Dictionary).get("name", "project"))
	return "editor/live/p%s" % proj.sha1_text().left(10)  # (a folder per project; core does not reach into ui/)


## The `world locbox` line that gives location `title` the index row `r` ({lo, hi, near, far}: objects_place.grown_row).
static func locbox_line(title: String, r: Dictionary) -> String:
	var lo: Array = r["lo"]
	var hi: Array = r["hi"]
	return "world locbox %s %.2f %.2f %.2f %.2f %.2f %.2f %.1f %.1f" % [title, lo[0], lo[1], lo[2], hi[0], hi[1], hi[2], float(r["near"]), float(r["far"])]


## The location the build writes the entity into, "" = not known yet: always the builder's own rule (steps/props.py bucket + naming, through
## live_ee.py --where, _resolve_grid). Without `location_grid` the title depends only on the layer and the `location` prop, so it is asked once
## per such pair (_title_of); with it, per entity (its cell).
func target_location(id: String) -> String:
	var e: Entity = ctx.doc.get_entity(id)
	if e.props.has("location_grid"):
		return str(_where.get(id, ""))
	return str(_title_of.get(_title_key(id), ""))


func _title_key(id: String) -> String:
	return ctx.doc.layer_of(id) + "|" + str(ctx.doc.get_entity(id).props.get("location", ""))


## Should `id` be added live now: a prop with a model, the link up, nothing built for it, not already being added / added.
func wants(id: String) -> bool:
	if not enabled or ctx.link == null or not ctx.link.is_connected_to_game() or not ctx.doc.has_entity(id):
		return false
	var e: Entity = ctx.doc.get_entity(id)
	if not e.kind in KINDS or (e.kind == "prop" and str(e.props.get("asset", "")) == "") or req_of.has(id):
		return false
	if str(e.props.get("asset", "")).begins_with("project:"):
		return false  # a model imported from Blender (or one that came with a prefab pack) is written by the build: it shows after Play
	return not ctx.objects.entities.has(id)


## Paste / Duplicate add a copy at its source's pose and move it to its place in the same call (Clipboard.paste: AddEntity, then
## MoveRules). Adding when that call is over gives the game the copy's final pose (2026-11-06, in-game: Ctrl+D).
func _on_added(id: String) -> void:
	if _added.is_empty():
		_spawn_added.call_deferred()
	_added[id] = true


func _spawn_added() -> void:
	var ids := _added.keys()
	_added.clear()
	for id: String in ids:
		if wants(id):
			spawn(id)


func _on_changed(id: String, _props: Array) -> void:
	if _added.has(id):
		return  # added in this call: _spawn_added adds it with its final props and pose
	if req_of.has(id) and ctx.doc.has_entity(id) and not ctx.objects.entities.has(id) \
			and model_key_of(id) != str(_model_of.get(id, "")):
		despawn(id)  # another model: a new copy (of another bundle); pose changes move it live instead
	elif int(req_of.get(id, 0)) > 0 and (ctx.doc.get_entity(id) as Entity).kind != "prop" and _props.any(func(k) -> bool: return str(k) in POSE):
		despawn(id)  # a light / decal / effect: LiveObjects does not move these live; the copy is made again at the new pose
	if wants(id):
		spawn(id)
	elif _is_prop(id):
		_mark_settle()  # a moved / changed prop (built or live): the files follow with the settle
		if int(req_of.get(id, 0)) > 0 and _props.any(func(k) -> bool: return str(k) in POSE):
			_resolve_grid.call_deferred()  # a live copy moved: its location's row may have to grow


func _on_removed(id: String) -> void:
	var was_live := req_of.has(id)
	despawn(id)
	if was_live or ctx.objects.entities.has(id):
		_mark_settle()


func _is_prop(id: String) -> bool:
	return ctx.doc.has_entity(id) and (ctx.doc.get_entity(id) as Entity).kind in KINDS


## LO: what changed live goes into the game's files with the next auto-settle (LiveTerrain's quiet window, its own switch).
func _mark_settle() -> void:
	_watch_builds()
	if enabled and ctx.live_terrain != null and ctx.link != null and ctx.link.is_connected_to_game():
		ctx.live_terrain.mark_settle()


## LiveTerrain exists after this node (GameOverlay creates it later): its build_began is joined on first use.
func _watch_builds() -> void:
	if ctx.live_terrain != null and not ctx.live_terrain.build_began.is_connected(begin_build):
		ctx.live_terrain.build_began.connect(begin_build)


## A build (Play, Build, the settle) begins: objects.json as the game's files hold it now, to tell later which locations changed only by live adds.
func begin_build() -> void:
	_snap = ctx.objects.entities.duplicate(true)


## Blink fix: the `build.py plan --live PATH=SHA1` arguments for the props locations whose new files hold exactly what the game shows (the
## built objects unchanged, every new one a live copy here): the sync then skips their `reload locations`, and after_sync gives the copies
## the build's keys in place (`lo rekey`) instead of removing them. Any other change in a location (a built object moved, removed or
## renumbered) keeps its reload. Called by PlayFlow.before_plan with the build directory.
func plan_args(build_dir: String) -> Array:
	_rekey.clear()
	if _snap.is_empty() or req_of.is_empty():
		return []
	var op := build_dir.path_join("out/objects.json")
	var mp := build_dir.path_join("manifest.json")
	var nd = JSON.parse_string(FileAccess.get_file_as_string(op)) if FileAccess.file_exists(op) else null
	var man = JSON.parse_string(FileAccess.get_file_as_string(mp)) if FileAccess.file_exists(mp) else null
	if not (nd is Dictionary and man is Dictionary):
		return []
	var ents: Dictionary = nd.get("entities", {})
	var locs := {}  # title -> {"held", "ids"}
	for id: String in ents:
		var rec: Dictionary = ents[id]
		if str(rec.get("step", "")) != "props":
			continue
		var st: Dictionary = locs.get_or_add(str(rec.get("location", "")), {"held": true, "ids": []})
		if _snap.has(id):
			var old: Dictionary = _snap[id]
			if str(old.get("oid", "")) != str(rec.get("oid", "")) or not _same_pos(old.get("pos"), rec.get("pos")):
				st["held"] = false
		elif int(req_of.get(id, 0)) > 0 and ctx.objects.live.has(id) and not _pairs(ctx.objects.live[id], rec).is_empty():
			(st["ids"] as Array).append(id)
		else:
			st["held"] = false
	for id: String in _snap:
		var o: Dictionary = _snap[id]
		if str(o.get("step", "")) == "props" and not ents.has(id) and locs.has(str(o.get("location", ""))):
			locs[str(o["location"])]["held"] = false
	var args: Array = []
	var files: Dictionary = man.get("files", {})
	for t: String in locs:
		if not locs[t]["held"] or (locs[t]["ids"] as Array).is_empty():
			continue
		for rel: String in files:
			if rel.begins_with(t + "."):
				args.append_array(["--live", "%s=%s" % [rel, str((files[rel] as Dictionary).get("sha1", ""))]])
		for id: String in locs[t]["ids"]:
			_rekey[id] = _pairs(ctx.objects.live[id], ents[id])
	return args


static func _same_pos(a, b) -> bool:
	return a is Array and b is Array and a.size() == 3 and b.size() == 3 and \
		Vector3(a[0], a[1], a[2]).distance_to(Vector3(b[0], b[1], b[2])) < 0.01


## [live key, built key, ...] of a copy and its built record (root, its nested, then each part and its nested: the same objects_place build,
## the same node order); [] when the shapes differ.
static func _pairs(live_rec: Dictionary, built: Dictionary) -> Array:
	var a := _keys(live_rec)
	var b := _keys(built)
	if a.size() != b.size() or a.is_empty():
		return []
	var out: Array = []
	for i in a.size():
		out.append_array([a[i], b[i]])
	return out


static func _keys(rec: Dictionary) -> Array:
	var out: Array = []
	for o: Dictionary in [rec] + (rec.get("parts", []) as Array):
		out.append(str(o.get("oid", "")))
		out.append_array((o.get("nested", []) as Array).map(func(n) -> String: return str(n)))
	return out


func spawn(id: String) -> void:
	var key := model_key_of(id)
	req_of[id] = 0
	_model_of[id] = key
	var m: Dictionary = _models.get(key, {})
	if m.is_empty():
		_models[key] = {"path": bundle_path(key), "state": "write", "res": {}, "waiting": [id]}
		_write_bundle(key, spec_props(id))
	elif str(m["state"]) == "ready":
		_instance(id, m)
	elif str(m["state"]) == "failed":
		_forget(id)
	else:
		(m["waiting"] as Array).append(id)


## S3D-P: a model the user is about to place (picked in the in-game selector): its bundle is written now, so the first click only adds.
## `props` = what an entity of it will have.
func prewarm(props: Dictionary) -> void:
	if not enabled or ctx.link == null or not ctx.link.is_connected_to_game():
		return
	standing(props)
	var key := model_key(props)
	if _models.has(key):
		return
	_models[key] = {"path": bundle_path(key), "state": "write", "res": {}, "waiting": []}
	_write_bundle(key, props)


## live_ee.py on a thread: the model's props in, the bundle in the dropzone and its objects' objectid48s out.
func _write_bundle(key: String, props: Dictionary) -> void:
	var dir := OS.get_user_data_dir().path_join("live_ee")
	DirAccess.make_dir_recursive_absolute(dir)
	var spec := dir.path_join("%s.json" % key.sha1_text().left(16))
	var f := FileAccess.open(spec, FileAccess.WRITE)
	f.store_string(JSON.stringify(props))
	f.close()
	var script := Paths.workspace().path_join("tools/editor/live_ee.py")
	var path := str((_models[key] as Dictionary)["path"])
	var t := Thread.new()
	_threads.append(t)
	t.start(func() -> void:
		var out: Array = []
		var args := [script, path, spec, "--ids", "instance"] + (["--dropzone", dropzone] if dropzone != "" else [])
		OS.execute(Paths.python(), args, out, true)
		var lines := "".join(out).strip_edges().split("\n")
		var res = null
		for i in range(lines.size() - 1, -1, -1):  # the answer is the last JSON line: a resized model's build prints its collision path after it
			if lines[i].begins_with("{"):
				res = JSON.parse_string(lines[i])
				break
		_bundle_written.call_deferred(key, res if res is Dictionary else {"ok": false, "error": "".join(out).right(300)}, t))


func _bundle_written(key: String, res: Dictionary, t: Thread) -> void:
	t.wait_to_finish()
	_threads.erase(t)
	var m: Dictionary = _models.get(key, {})
	if m.is_empty():
		return
	if not res.get("ok", false):
		_model_failed(key, str(res.get("error", "?")))
		return
	m["res"] = res
	m["state"] = "ready"
	var waiting: Array = m["waiting"]
	m["waiting"] = []
	for id: String in waiting:
		if req_of.get(id, -1) == 0 and str(_model_of.get(id, "")) == key:
			_instance(id, m)


func _model_failed(key: String, why: String) -> void:
	var m: Dictionary = _models.get(key, {})
	m["state"] = "failed"  # this model is not tried again in this session (a changed prop is another model)
	for id: String in m.get("waiting", []):
		if ctx.doc.has_entity(id):
			message.emit("Live add of %s failed: %s" % [ctx.doc.display_name(id), why])
		_forget(id)
	m["waiting"] = []


func _instance(id: String, m: Dictionary) -> void:
	var target := target_location(id)
	if target == "":  # its location's title is not known yet (live_ee.py --where)
		if _where_wait.is_empty():
			_resolve_grid.call_deferred()
		_where_wait[id] = true
		return
	var pose := live.pose_now(id, null)
	_pose[id] = pose
	var parts := PackedStringArray(["lo add", target, str(m["path"])])
	for v: float in LiveObjects.transform_to_xf(pose):
		parts.append("%.5f" % v if absf(v) < 100.0 else "%.3f" % v)
	parts.append_array(["inst", "keep", "tag=" + id])
	ctx.link.request(" ".join(parts), func(r: Dictionary) -> void:
		if req_of.get(id, -1) != 0 or str(_model_of.get(id, "")) != model_key_of(id):
			if r.get("ok", false):  # removed or re-added meanwhile: this copy is nobody's
				var k: Array = r.get("keys", [])
				if k.is_empty() and not (r.get("objects", []) as Array).is_empty():
					k = [str((r["objects"][0] as Dictionary).get("oid_raw", ""))]
				if not k.is_empty():
					ctx.link.request("lo rm %s" % str(k[0]))
			return
		if not r.get("ok", false):
			_forget(id)
			if str(r.get("error", "")).begins_with("timeout"):  # the game may still make it (a slow first load): no copy of nobody's
				ctx.link.request("lo rm tag=" + id)
			message.emit("Live add of %s: %s" % [ctx.doc.display_name(id), str(r.get("error", r.get("problems", "?")))])
			return
		_placed(id, m, int(r.get("ud", 0)), bool(r.get("pending", false))), ADD_TIMEOUT_MS)


## The game made (or registered) the copy: the entity gets a live record (objects.json shape, the copy's full keys).
func _placed(id: String, m: Dictionary, ud: int, pending: bool) -> void:
	req_of[id] = maxi(ud, 1)
	var built: Array = (m.get("res", {}) as Dictionary).get("objects", [])
	if built.is_empty():
		return
	var objs: Array = []
	for b: Dictionary in built:  # live_ee.py's objects in .epe order = the copy's top-level objects in the same order
		var o: Dictionary = b.duplicate(true)
		o["oid"] = key_of(str(o["oid"]), ud)
		o["nested"] = (o.get("nested", []) as Array).map(func(n) -> String: return key_of(str(n), ud))
		objs.append(o)
	var pos: Vector3 = (_pose[id] as Transform3D).origin
	var rec: Dictionary = objs[0]
	rec["pos"] = [pos.x, pos.y, pos.z]
	rec["parts"] = objs.slice(1)
	rec["live"] = ud
	rec["kind"] = ctx.doc.get_entity(id).kind
	rec["location"] = target_location(id)
	ctx.objects.set_live(id, rec)
	live.mark_dirty(id)
	spawned.emit(id)
	_mark_settle()
	_resolve_grid.call_deferred()  # its location's live index row (it may lie outside the built box)
	if pending:
		message.emit("%s is placed: it appears when its location streams in (the settle writes it into the files)" % ctx.doc.display_name(id))
	else:
		message.emit("%s stands in the game now (a real object of its location; the settle writes it into the files)" % ctx.doc.display_name(id))


func model_key_of(id: String) -> String:
	return model_key(spec_props(id)) if ctx.doc.has_entity(id) else ""


## One live_ee.py --where run (on a thread) for the waiting location_grid entities (their cell's location) and every live copy (the index rows
## the next build writes for their locations: a location streams where its objects are, so one placed far from its location's built box
## must grow that box now, `world locbox`, or the location is not loaded when the player is there). The builder's own rules (bucket,
## world_entry); one run at a time, a request meanwhile runs once more after it.
func _resolve_grid() -> void:
	_rows_due = true
	if _where_busy:
		return
	var items: Array = []
	var seen := {}
	for id: String in _where_wait.keys() + req_of.keys():
		if seen.has(id) or not ctx.doc.has_entity(id) or ctx.objects.entities.has(id):
			continue
		seen[id] = true
		if not (_where_wait.has(id) and req_of.get(id, -1) == 0) and int(req_of.get(id, 0)) <= 0:
			continue
		var o := live.pose_now(id, null).origin
		items.append({"id": id, "layer": ctx.doc.layer_of(id), "props": ctx.doc.get_entity(id).props, "pos": [o.x, o.y, o.z]})
	var proj := str(ctx.project.get("dir", ""))
	if proj == "":  # no project folder (a test document): nothing to ask; never run live_ee.py without one (an empty argument is dropped and it would read stdin)
		return
	_where_wait.clear()
	_rows_due = false
	if items.is_empty():
		return
	_where_busy = true
	var spec := OS.get_user_data_dir().path_join("live_ee").path_join("where.json")
	DirAccess.make_dir_recursive_absolute(spec.get_base_dir())
	var f := FileAccess.open(spec, FileAccess.WRITE)
	f.store_string(JSON.stringify(items))
	f.close()
	var t := Thread.new()
	_threads.append(t)
	t.start(func() -> void:
		var out: Array = []
		OS.execute(Paths.python(), [Paths.workspace().path_join("tools/editor/live_ee.py"), "--where", proj, spec], out, true)
		var lines := "".join(out).strip_edges().split("\n")
		var res = JSON.parse_string(lines[lines.size() - 1]) if not lines.is_empty() else null
		_grid_resolved.call_deferred(res if res is Dictionary else {"ok": false, "error": "".join(out).right(300)}, t))


func _grid_resolved(res: Dictionary, t: Thread) -> void:
	t.wait_to_finish()
	_threads.erase(t)
	_where_busy = false
	var got: Dictionary = res.get("where", {})
	for id: String in got:
		if not ctx.doc.has_entity(id):
			continue
		if (ctx.doc.get_entity(id) as Entity).props.has("location_grid"):
			_where[id] = str(got[id])
		else:
			_title_of[_title_key(id)] = str(got[id])
	var rows: Dictionary = res.get("rows", {})
	for title: String in rows:
		var line := locbox_line(title, rows[title])
		if str(_row_sent.get(title, "")) != line and ctx.link != null and ctx.link.is_connected_to_game():
			_row_sent[title] = line
			ctx.link.request(line)
	for id: String in got:
		var m: Dictionary = _models.get(str(_model_of.get(id, "")), {})
		if req_of.get(id, -1) == 0 and str(m.get("state", "")) == "ready" and target_location(id) != "":
			_instance(id, m)
	if not res.get("ok", false):
		message.emit("Live objects: where they stream could not be worked out: %s" % str(res.get("error", "?")))
	if _rows_due or not _where_wait.is_empty():
		_resolve_grid.call_deferred()


func _on_event(ev: Dictionary) -> void:
	if str(ev.get("ev", "")) != "lo" or str(ev.get("what", "")) != "readd" or ev.get("ok", true):
		return
	var id := str(ev.get("tag", ""))
	if ctx.doc.has_entity(id):
		message.emit("%s did not come back with its location: %s" % [ctx.doc.display_name(id), str(ev.get("error", "?"))])


## The full object-map key (16 hex digits) of objectid48 `oid48` with user-data word `ud` (pick_math::KeyFromOid48); ud 0 keeps the
## 12-digit objectid48 (the short id finds it).
static func key_of(oid48: String, ud: int) -> String:
	if ud == 0:
		return oid48
	var v := oid48.hex_to_int()
	return "%016x" % ((v >> 16) | ((v & 0xffff) << 32) | (ud << 48))


func despawn(id: String) -> void:
	if not req_of.has(id):
		return
	var ud := int(req_of[id])
	_forget(id)
	if ud > 0 and ctx.link != null and ctx.link.is_connected_to_game():
		ctx.link.request("lo rm tag=" + id)


func _forget(id: String) -> void:
	req_of.erase(id)
	_where.erase(id)
	_model_of.erase(id)
	_pose.erase(id)
	ctx.objects.drop_live(id)


## A Play / Install / settle finished: entities the build now has come from their real location (the reload of that location made the DLL
## forget their copies); their live records go. A copy the build lacks (added while it built) that the reload took away is added again.
func after_sync() -> void:
	_row_sent.clear()
	var unbuilt: Array = []
	for id: String in req_of.keys():
		if ctx.objects.entities.has(id) and _rekey.has(id) and ctx.link != null and ctx.link.is_connected_to_game():
			_take_build_keys(id, _rekey[id])  # blink fix: its location was not reloaded; the copy becomes the file's object
		elif ctx.objects.entities.has(id):
			despawn(id)
		elif int(req_of[id]) > 0:
			unbuilt.append(id)
	if unbuilt.is_empty() or ctx.link == null or not ctx.link.is_connected_to_game():
		return
	ctx.link.request("lo list", func(r: Dictionary) -> void:
		var tags := {}
		for e in r.get("registry", []):
			tags[str((e as Dictionary).get("tag", ""))] = true
		for id: String in unbuilt:
			if req_of.get(id, -1) is int and int(req_of.get(id, -1)) > 0 and not tags.has(id):
				_forget(id)
				if wants(id):
					spawn(id))


## Blink fix: the copy of `id` takes the build's keys in place (`lo rekey`), then the DLL forgets it (the file holds it now) and the record goes.
func _take_build_keys(id: String, pairs: Array) -> void:
	var name := ctx.doc.display_name(id) if ctx.doc.has_entity(id) else id
	_forget(id)
	_rekey.erase(id)
	ctx.link.request("lo rekey " + " ".join(PackedStringArray(pairs)), func(r: Dictionary) -> void:
		if not r.get("ok", false):
			message.emit("%s: the copy could not take the build's ids (%s); it stays until its location reloads" % [name, str(r.get("error", r.get("pairs", "?"))).left(160)])
		ctx.link.request("lo forget tag=" + id))


## Another game process (its copies died with the old one), or this editor's first connection (a game that still holds copies an earlier
## editor session placed: `lo clear` removes them): what the game does not have yet (added since the last build) is added again.
func _on_link_state(st: String) -> void:
	if st != GameLink.CONNECTED:
		return
	_watch_builds()
	var pid := int(ctx.link.hello.get("pid", 0))
	if pid != _pid:
		_pid = pid
		for id: String in req_of.keys():
			_forget(id)
		_models.clear()
		ctx.link.request("lo clear", func(_r: Dictionary) -> void: _spawn_all())
		return
	_spawn_all()


func _spawn_all() -> void:
	for id: String in ctx.doc.entities:
		if wants(id):
			spawn(id)


func _exit_tree() -> void:
	for t: Thread in _threads:
		t.wait_to_finish()
	_threads.clear()
