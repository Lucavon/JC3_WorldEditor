extends SceneTree
## RL-5 tests: the editor's live road feed (core/live_roads.gd) against the LT-4 stub worker (answers the `roads` op like tools/re/lt_live.py serve:
## RLP1 piece file, LTP1 payloads, issues, settle) and the LT-4 stub link (answers `rl status` / `rl set` / `lt apply` like the DLL), driven by the
## real gestures on a real MapView (ShapeHandles drag, Shift+click insert, Shift+click beyond an open end). Checks: a drag sends at most one preview
## per PREVIEW_MS (10 Hz) and one at a time, with ALL road lines of the layer in document order and the changed ids; each preview's pieces go out
## as `rl set`; the release sends the final request (the worker reverts a drag that ended where it began); the final's payloads go out as `lt apply`
## BEFORE `rl set`, the issues reach the road check layer; undo / redo / typed edits send a final request without a preview; the extension gesture
## (Shift+click beyond an open end, a "+" ghost) adds a point before the start / after the end, keeps a join on its old point (Junctions.reindex),
## is one undo step and needs no game; a `settle` reply says "applies at the next settle" and marks the auto-settle; the DLL probe (`rl status`):
## old mod, a game that switched live roads off itself; settle-only properties; Live terrain off; edits made during a settle go again; the warm-up.
## Live roads are part of the live link, like Live terrain (no install / Enable step of their own, nothing parsed from the game's jc3mod.ini): the last part of `test_ui` checks it in
## the real main window (no Enable action or button, the one old-mod message, the quiet line of a game that switched live roads off itself).
## Run (from workspace/godot/editor):  ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_rl5_tests.gd

const LT4 = preload("res://tests/run_lt4_tests.gd")


## A live bake that only counts what it is asked for.
class CountingBake:
	extends LiveBake
	var wants := 0

	func want() -> void:
		wants += 1

	func busy() -> bool:
		return wants > 0


const TOKEN := "rl5-token"
const S := "layer:ent_island"

var fails := 0
var checks := 0
var stub
var wk
var now_ms := 1000000
var lt: LiveTerrain
var lr: LiveRoads
var ctx: EditorContext
var doc: Document
var map: MapView
var origin: Vector2
var rc_layer: RoadCheckLayer
var outd := ""
# the stubs' behaviour, set by the checks
var worker_settle = null
var worker_fail := false
var worker_no_pieces := false
var rl_status_reply := {"ok": true}
var rl_set_reply := {}
# RL-5b: what the stub worker / game do about the lagging parts
var w_material := false  # `material_pending` in every roads reply
var w_graph = null  # `graph` in every roads reply: "reload" | "settle" | null
var w_material_fail := false
var w_material_skipped := ""
var w_beds := false  # the floor of a road in a tunnel moved, and nothing else of the ground
var w_graph_settle := ""
var w_graph_fail := false
var rl_graph_probe := {"ok": false, "error": "usage: rl graph PATH (a roadgraphc file) | rl set PATH | rl status [OID ...]"}
var rl_graph_set := {}
var pend_material := false  # the stub game keeps material payloads pending (a patch it has not built: `{ok: true, pending: true}`, the DLL's answer since F2)
var pend_ground := false  # ... and the road's ground payloads
var w_veg_rects: Array = [[-11000.0, 4500.0, -10900.0, 4600.0]]  # the corridor rects the stub worker's `roads_veg` reply carries (the area `world vegx 4` covers after the trees)
var chip_at := {}  # the chip text at the moment the worker got each kind of request
var w_release_reply := {}  # RL-5c: what the stub worker answers to `roads_release` ({} = ok)
var held_reply := {"ok": false, "error": "unknown op"}  # R2a: what the stub worker answers to `roads_held` (an old worker does not know it)
var sha_of := ""  # the sha1 of the last graph file the stub worker wrote
# role-play 14.6 (finding 2): the stub game answers the next `lt apply` of a kind `stale base`, with the DLL's own text (live_terrain_apply_math.h)
const STALE_BASE := "stale base: positions is 3505ddb0 in the game, payload base ccf74c9a (re-streamed or edited since; re-read and re-send)"
var lt_stale := {"ground": 0, "material": 0}  # kind -> how many of the next `lt apply` of that kind are answered `stale base`
var stale_seen: Array = []  # what the chips said at each of those answers
# R3 (RL-10 trees, RL-9 junctions): what the stub game / worker do about them
var veg_probe := {"ok": false, "error": "unknown command: veg"}  # the game's answer to `veg persist list` (an old mod: no such command)
var veg_set_fail := {}  # a whole `veg set` answer (empty = the per-block answers below)
var veg_refuse := {}  # block key -> [reason, times left, kept (optional)]: the stub game refuses that block (kept: and keeps it for the stream-in, like the real DLL since review2 #3)
var veg_kept := {}  # "L,tx,tz,tl,layer" -> state ("unloaded" pending | "applied" | "streamed_out"): what the stub game lists in `veg persist list` (the DLL's rows)
var veg_sets: Array = []  # the `veg set` paths the stub game got
var w_veg_blocks: Array = []  # the stub worker's current removal sets (VEG1 blocks): what `roads_veg` sends when it changed
var w_veg_sent := {}  # "L,tx,tz,tl,layer" -> {set, state, n}: the stub worker's record of a block it sent (sent | kept | applied | owed)
var veg_acks: Array = []  # the block rows of every `veg_ack` the stub worker got
var w_veg_rest := false
var w_veg_fail := false
var w_veg_settle = null  # a released worker answers `settle`
var w_objects = null  # `objects` of every final roads reply (a road the build does not have)
var lo_add_reply := {"ok": true, "added": 2, "regs": []}  # the game's answer to `lo add`
var rl_status_of := {}  # ... to `rl status OID...`
var w_junctions_settle: Array = []  # `junctions_settle` of every roads reply


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/rl5/test")
	DirAccess.make_dir_recursive_absolute(d)
	return d


func W(x: float, z: float) -> Vector2:
	return origin + Vector2(x, z)


func sp(x: float, z: float) -> Vector2:
	return map.world_to_screen(W(x, z))


func pts_of(id: String) -> Array:
	return doc.get_prop(id, "points")


func mouse(pos: Vector2, pressed: bool, shift := false) -> void:
	var b := InputEventMouseButton.new()
	b.button_index = MOUSE_BUTTON_LEFT
	b.pressed = pressed
	b.position = pos
	b.shift_pressed = shift
	map._gui_input(b)


func move(pos: Vector2) -> void:
	var m := InputEventMouseMotion.new()
	m.position = pos
	m.button_mask = MOUSE_BUTTON_MASK_LEFT
	map._gui_input(m)


## Pumps the stubs, the link and the services (the fake clock stays where it is) until cond() or 5 s of wall time.
func until(cond: Callable, ms: int = 5000) -> bool:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		pump()
		if cond.call():
			return true
		await process_frame
	return false


func pump() -> void:
	stub.pump()
	ctx.link.poll()
	lt.tick(now_ms)
	lr.tick(now_ms)


## Advances the fake clock and lets everything in flight finish.
func step(ms: int) -> void:
	now_ms += ms
	for i in 8:
		pump()
		await process_frame


func sha1_of(path: String) -> String:
	var h := HashingContext.new()
	h.start(HashingContext.HASH_SHA1)
	h.update(FileAccess.get_file_as_bytes(path))
	return h.finish().hex_encode()


func roads_reqs(preview) -> Array:
	return wk.ops("roads").filter(func(r: Dictionary) -> bool: return not r.has("warm") and (preview == null or bool(r["preview"]) == preview))


## The last command line that begins with `prefix` ("" = none).
func last_line(prefix: String) -> String:
	var out := ""
	for l: String in stub.lines:
		if l.begins_with(prefix):
			out = l
	return out


func line_index(prefix: String, from := 0) -> int:
	for i in range(from, stub.lines.size()):
		if (stub.lines[i] as String).begins_with(prefix):
			return i
	return -1


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	await test_extension_gesture()
	await test_feed()
	await test_sculpt_log()
	await test_states()
	await test_lag()
	await test_release()
	await test_fixes()
	await test_words()
	await test_steps()
	await test_gates()
	await test_session_trace()
	await test_settle_stops()
	await test_held()
	await test_new_road()
	await test_deleted_road()
	await test_veg()
	await test_ui()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


# --- the world ---------------------------------------------------------------------------------

func fresh(with_game := true) -> void:
	if map != null:
		map.queue_free()
	for n: Node in [lr, lt, ctx.link if ctx != null else null]:  # the services of the previous part (their link, their timers) stop with it
		if n != null and is_instance_valid(n):
			n.queue_free()
	lr = null
	lt = null
	await process_frame
	doc = StubProjectLoader.new().make_test_project()
	give_roads(doc)
	map = MapView.new()
	map.size = Vector2(1200, 900)
	root.add_child(map)
	map.setup(doc)
	map.focus_rect(Rect2(W(-60, -60), Vector2(520, 380)))
	ctx = EditorContext.new()
	ctx.doc = doc
	ctx.tools = map.tools
	ctx.selection = map.selection
	if with_game:
		stub = LT4.Stub.new()
		check(stub.start(), "stub link listening")
		var lf := _tmp().path_join("jc3mod_link.json")
		var f := FileAccess.open(lf, FileAccess.WRITE)
		f.store_string(JSON.stringify({"proto": 1, "port": stub.port, "token": TOKEN, "pid": 4444}))
		f.close()
		ctx.link = GameLink.new()
		ctx.link.link_file = lf
		ctx.link.retry_ms = 50
		root.add_child(ctx.link)
		outd = _tmp().path_join("out")
		DirAccess.make_dir_recursive_absolute(outd)
		lt = LiveTerrain.new()
		root.add_child(lt)
		lt.clock = func() -> int: return now_ms
		lt.setup(ctx)
		lt.dropzone = _tmp().path_join("dropzone")
		lt.out_dir = outd
		wk = LT4.StubWorker.new()
		lt.worker = wk
		wk.responder = _worker
		stub.responder = _game
		lr = LiveRoads.new()
		root.add_child(lr)
		lr.clock = func() -> int: return now_ms
		lr.setup(ctx, lt)
		rc_layer = RoadCheckLayer.new(ctx)
		rc_layer.auto = false
		rc_layer.attach(map)
		map.add_layer(rc_layer)
		reset_stub()
		check(await until(func() -> bool: return ctx.link.is_connected_to_game()), "link up")
		check(await until(func() -> bool: return lr.dll == "ok"), "`rl status` answered: the game's mod has live roads")
	await process_frame


## The test project's roads: the island layer carries live roads, the stub project's own road goes, `ra` and `rb` are the tests' (also in the main window's document).
func give_roads(d: Document) -> void:
	d.get_entity("ent_island").props["kind"] = "island"  # (the stub project's layers carry no kind: live roads are for island layers)
	d.remove_entity("ent_road1")  # (the stub project's road has no points: the tests bring their own)
	origin = d.world_pos("ent_island")
	d.load_entity("road", "ra", "ent_island", {"name": "A", "pos": Vector2(0, 0), "closed": false, "segments": 1,
		"points": [[0.0, 10.0, 0.0], [100.0, 12.0, 0.0], [200.0, 14.0, 0.0]]})
	d.load_entity("road", "rb", "ent_island", {"name": "B", "pos": Vector2(0, 0), "closed": false, "segments": 1,
		"points": [[200.0, 14.0, 100.0], [200.0, 14.0, 300.0], [400.0, 14.0, 300.0]]})
	d.dirty = false


## Every switch of the stub game and worker back to its default (the part before leaves its own).
func reset_stub() -> void:
	worker_settle = null
	worker_fail = false
	worker_no_pieces = false
	rl_status_reply = {"ok": true}
	rl_set_reply = {}
	w_material = false
	w_graph = null
	w_material_fail = false
	w_material_skipped = ""
	w_beds = false
	w_graph_settle = ""
	w_graph_fail = false
	rl_graph_probe = {"ok": false, "error": "usage: rl graph PATH (a roadgraphc file) | rl set PATH | rl status [OID ...]"}
	rl_graph_set = {}
	pend_material = false
	pend_ground = false
	w_veg_rects = [[-11000.0, 4500.0, -10900.0, 4600.0]]
	w_release_reply = {}
	chip_at = {}
	veg_probe = {"ok": false, "error": "unknown command: veg"}
	veg_set_fail = {}
	veg_refuse = {}
	veg_kept = {}
	veg_sets = []
	w_veg_blocks = []
	w_veg_sent = {}
	veg_acks = []
	w_veg_rest = false
	w_veg_fail = false
	w_veg_settle = null
	w_junctions_settle = []
	w_objects = null
	lo_add_reply = {"ok": true, "added": 2, "regs": []}
	rl_status_of = {}
	lt_stale = {"ground": 0, "material": 0}
	stale_seen = []


## The stub worker: the `roads` op as lt_live.py answers it.
func _worker(req: Dictionary) -> Dictionary:
	if req["op"] == "warm":
		return {"ok": true, "warm": req["patches"]}
	if req["op"] == "roads_held":
		return held_reply
	if req["op"] == "roads_release":
		return w_release_reply if not w_release_reply.is_empty() else {"ok": true, "released": ["pads.npy", "heightmap.npy"]}
	if req["op"] == "roads_material":
		chip_at["material"] = lr.chip_text()
		if w_material_fail:
			return {"ok": false, "error": "RuntimeError: the material broke"}
		if w_material_skipped != "":
			return {"ok": true, "stroke": req["stroke"], "patches": [], "skipped": [{"skipped": w_material_skipped}], "ms": {"op": 1.0}}
		var mp := outd.path_join("ltp1_09_08_40_%d_rm.bin" % int(req["stroke"]))
		var mf := FileAccess.open(mp, FileAccess.WRITE)
		mf.store_string("LTP1")
		mf.close()
		return {"ok": true, "stroke": req["stroke"], "patches": [{"x": 8, "z": 40, "path": mp, "ms": 5.0, "bytes": 4, "partial": true}], "skipped": [], "ms": {"op": 20.0}}
	if req["op"] == "resend":  # (a `stale base` came back: the worker reads the patch again and makes its payload again)
		var rp := outd.path_join("ltp1_09_08_40_%d_rs.bin" % int(req["stroke"]))
		var rf := FileAccess.open(rp, FileAccess.WRITE)
		rf.store_string("LTP1")
		rf.close()
		return {"ok": true, "stroke": req["stroke"], "patches": [{"x": 8, "z": 40, "path": rp, "ms": 5.0, "bytes": 4}], "ms": 5.0}
	if req["op"] == "roads_veg":
		return _worker_veg(req)
	if req["op"] == "veg_ack":
		return _worker_veg_ack(req)
	if req["op"] == "roads_graph":
		if req.get("warm", false):
			return {"ok": true, "stroke": req["stroke"], "graph": null, "settle": null, "ms": {"op": 1.0}}
		chip_at["graph"] = lr.chip_text()
		if w_graph_fail:
			return {"ok": false, "error": "RuntimeError: the graph broke"}
		if w_graph_settle != "":
			return {"ok": true, "stroke": req["stroke"], "graph": null, "settle": w_graph_settle, "ms": {"op": 1.0}}
		var gp := outd.path_join("roadgraph_%d_1.roadgraphc" % int(req["stroke"]))
		var gf := FileAccess.open(gp, FileAccess.WRITE)
		gf.store_string("GRPH %d" % int(req["stroke"]))
		gf.close()
		sha_of = sha1_of(gp)
		return {"ok": true, "stroke": req["stroke"], "graph": gp, "sha1": sha_of, "edges": 4, "nodes_moved": 1, "samples": 10, "settle": null, "ms": {"op": 30.0}}
	if req["op"] != "roads":
		return {"ok": true}
	if worker_fail:
		return {"ok": false, "error": "RuntimeError: the worker broke"}
	if req.has("warm"):
		return {"ok": true, "warm": [[8, 40], [9, 40]], "payloads": [], "issues": [], "settle": null, "pieces": null, "ms": {"op": 3.0}}
	var stroke := int(req["stroke"])
	if not bool(req["preview"]):
		chip_at["ground"] = lr.chip_text()
	var rep := {"ok": true, "stroke": stroke, "pieces": null, "payloads": [], "issues": [], "settle": worker_settle, "ms": {"op": 12.0, "total": 11.0},
		"sent": [{"oid": "0123456789ab", "name": "A road 0", "n": 8}], "material_pending": w_material, "graph": w_graph, "junctions_settle": w_junctions_settle}
	if worker_settle != null:
		rep["sent"] = []
		return rep
	if not worker_no_pieces:
		var path := outd.path_join("rlp1_%d_1.bin" % stroke)
		var f := FileAccess.open(path, FileAccess.WRITE)
		f.store_string("RLP1")
		f.close()
		rep["pieces"] = path
	if not bool(req["preview"]):
		var lp := outd.path_join("ltp1_09_08_40_%d.bin" % stroke)
		var g := FileAccess.open(lp, FileAccess.WRITE)
		g.store_string("LTP1")
		g.close()
		rep["objects"] = w_objects
		rep["payloads"] = [] if w_beds else [{"x": 8, "z": 40, "path": lp, "ms": 20.0}]
		rep["beds"] = w_beds
		rep["issues"] = [{"severity": "error", "rule": "FLAT", "kind": "road", "entity": "ra", "name": "A", "msg": "A is not flat there", "pos": [50.0, 0.0],
			"runs": [[[40.0, 0.0], [60.0, 0.0]]], "segments": [0], "nodes": [1], "also": false}]
	return rep


## The stub game: the DLL's commands.
func _game(cmd: String) -> Dictionary:
	if cmd.begins_with("lt apply "):
		var stale_kind := "material" if cmd.ends_with("_rm.bin") else "ground"
		if int(lt_stale[stale_kind]) > 0:
			lt_stale[stale_kind] = int(lt_stale[stale_kind]) - 1
			stale_seen.append({"kind": stale_kind, "roads": lr.chip_text(), "terrain": lt.chip_text(), "tip": lr.chip_tooltip(), "terrain_tip": lt.chip_tooltip(), "resending": lt.resending()})
			return {"ok": false, "refused": STALE_BASE, "error": "refused"}
		if (pend_material and cmd.ends_with("_rm.bin")) or (pend_ground and not cmd.ends_with("_rm.bin")):
			return {"ok": true, "pending": true, "applied": [], "why": "no stream map holds a constructed LOD 9 TerrainPatch at 8,40", "persist": {"kept": true, "state": "pending"}, "ms": 0.3}
		return {"ok": true, "applied": ["height"], "ms": 0.4}
	if cmd == "rl graph":
		return rl_graph_probe
	if cmd.begins_with("rl graph "):
		if not rl_graph_set.is_empty():
			return rl_graph_set
		return {"ok": true, "sha1": sha1_of(cmd.trim_prefix("rl graph ")), "ms": 4.0}
	if cmd == "rl status":
		return rl_status_reply
	if cmd.begins_with("rl status "):
		return {"ok": true}.merged(rl_status_of)
	if cmd.begins_with("lo add "):
		return lo_add_reply
	if cmd == "veg persist list":
		return _game_veg_list()
	if cmd.begins_with("veg set "):
		return _game_veg(cmd.trim_prefix("veg set "))
	if cmd.begins_with("rl set "):
		if not rl_set_reply.is_empty():
			return rl_set_reply
		return {"ok": true, "stroke": 1, "applied": [{"oid": "0123456789ab", "n": 8, "regen": "near"}], "refused": [], "ms": 0.1}
	return {"ok": true}


# --- R3 (RL-10): the baked trees a corridor clears (build/rl10/plan.md, rl47-lag.md section 12) -------------------

const BLOCK_A := {"stream_lod": 10, "tile": [11, 44, 9], "layer": "417ff8ea", "count": 1548, "base": "b8623860", "remove": [1, 2, 3]}
const BLOCK_B := {"stream_lod": 11, "tile": [2, 11, 11], "layer": "4cc36b0f", "count": 133, "base": "6a772fc9", "remove": [7, 8, 9, 10, 11]}


func block(b: Dictionary, remove: Array) -> Dictionary:
	var d := b.duplicate(true)
	d["remove"] = remove
	return d


func key_a() -> String:
	return LiveRoadsVeg.key_of([10, 11, 44, 9])


func key_b() -> String:
	return LiveRoadsVeg.key_of([11, 2, 11, 11])


func rk_b() -> String:  # (the key of B's ack row: the tile plus its layer)
	return key_b() + "," + str(BLOCK_B["layer"])


## The stub worker's `roads_veg` (rl47-lag.md section 14): a block is sent when it is named in `stale`, owed (the game refused it) or its set changed (a block with no record and an empty set is
## not); every block with a record is pending until `veg_ack` says what the game did (sent | kept | applied | owed); `removed` counts applied blocks only.
func _worker_veg(req: Dictionary) -> Dictionary:
	chip_at["veg"] = lr.chip_text()
	if w_veg_fail:
		return {"ok": false, "error": "RuntimeError: the trees broke"}
	if w_veg_settle != null:
		var rel := {"ok": true, "stroke": req["stroke"], "payload": null, "blocks": 0, "restored": 0, "rest_at_settle": false,
			"skipped": [{"tile": null, "why": str(w_veg_settle)}], "settle": str(w_veg_settle), "released": true, "ms": {"op": 1.0}}
		rel.merge(_veg_counts())
		return rel
	var stale: Array = (req.get("stale", []) as Array).map(func(k) -> String: return LiveRoadsVeg.key_of(k))
	var due: Array = []
	var restored := 0
	for b: Dictionary in w_veg_blocks:
		var tk := LiveRoadsVeg.key_of([b["stream_lod"], b["tile"][0], b["tile"][1], b["tile"][2]])
		var k := tk + "," + str(b["layer"])
		var cur := JSON.stringify(b["remove"])
		var rec: Dictionary = w_veg_sent.get(k, {})
		var owed := stale.has(tk) or str(rec.get("state", "")) == "owed"
		if not owed and str(rec.get("set", "[]")) == cur:
			continue
		due.append(b)
		w_veg_sent[k] = {"set": cur, "state": "sent", "n": (b["remove"] as Array).size()}
		restored += 1 if (b["remove"] as Array).is_empty() else 0
	var rep := {"ok": true, "stroke": req["stroke"], "payload": null, "blocks": due.size(), "restored": restored, "rest_at_settle": w_veg_rest, "skipped": [], "ms": {"op": 2.0}, "rects": w_veg_rects}
	rep.merge(_veg_counts())
	if not due.is_empty():
		var path := outd.path_join("veg_%d_%d.json" % [int(req["stroke"]), wk.ops("roads_veg").size()])
		var f := FileAccess.open(path, FileAccess.WRITE)
		f.store_string(JSON.stringify({"format": "VEG1", "stroke": req["stroke"], "blocks": due}))
		f.close()
		rep["payload"] = path
	return rep


func _veg_counts() -> Dictionary:
	var removed := 0
	var pending := 0
	var pending_removed := 0
	var kept_n := 0
	for k: String in w_veg_sent:
		var v: Dictionary = w_veg_sent[k]
		if v["state"] == "applied":
			removed += int(v["n"])
		else:
			pending += 1
			pending_removed += int(v["n"])
			kept_n += 1 if v["state"] == "kept" else 0
	return {"removed": removed, "pending": pending, "pending_removed": pending_removed, "kept": kept_n}


## The stub worker's `veg_ack`: the game's answer per block (applied: a restore's record goes; kept; refused: owed).
func _worker_veg_ack(req: Dictionary) -> Dictionary:
	var n := {"applied": 0, "kept": 0, "owed": 0, "unknown": 0}
	for b: Dictionary in req["blocks"]:
		veg_acks.append(b)
		var k := LiveRoadsVeg.key_of([b["stream_lod"], b["tile"][0], b["tile"][1], b["tile"][2]]) + "," + str(b["layer"])
		if not w_veg_sent.has(k):
			n["unknown"] += 1
			continue
		match str(b["result"]):
			"applied":
				if int(w_veg_sent[k]["n"]) > 0:
					w_veg_sent[k]["state"] = "applied"
				else:
					w_veg_sent.erase(k)
				n["applied"] += 1
			"kept":
				w_veg_sent[k]["state"] = "kept"
				n["kept"] += 1
			_:
				w_veg_sent[k]["state"] = "owed"
				n["owed"] += 1
	return {"ok": true, "acked": n}.merged(_veg_counts())


## The stub game's `veg set PATH`: per block written, or refused with the reason of `veg_refuse` (a count of times; 0 = taken from then on).
func _game_veg_list() -> Dictionary:
	if not bool(veg_probe.get("ok", false)):
		return veg_probe
	var rows: Array = []
	for k: String in veg_kept:
		var p := k.split(",")  # ("L,tx,tz,tl,layer")
		# live_veg.cpp KeptJson: a pending set (its tile has not streamed in) is `state: unloaded, pending: true, now/crc: null`; after the stream-in `applied`
		# (pending false); `streamed_out` = applied once, its tile gone again (state unloaded, pending false)
		var st: String = veg_kept[k]
		var pend := st == "unloaded"
		var row := {"stream_lod": int(p[0]), "tile": [int(p[1]), int(p[2]), int(p[3])], "layer": p[4], "state": "unloaded" if st == "streamed_out" else st, "pending": pend,
			"file": 1548, "base": "b8623860", "now": null if pend else 1540, "crc": null if pend else "0a1b2c3d", "removed": 8, "y": 0, "reapplied": 0, "stroke": 7}
		rows.append(row)
	var out := veg_probe.duplicate()
	out["blocks"] = rows
	out["kept"] = rows.size()
	return out


func _game_veg(path: String) -> Dictionary:
	veg_sets.append(path)
	if not veg_set_fail.is_empty():
		return veg_set_fail
	var d = JSON.parse_string(FileAccess.get_file_as_string(path))
	var out: Array = []
	var refused := 0
	var kept_n := 0
	for b: Dictionary in d["blocks"]:
		var k := LiveRoadsVeg.key_of([b["stream_lod"], b["tile"][0], b["tile"][1], b["tile"][2]])
		var row := {"stream_lod": b["stream_lod"], "tile": b["tile"], "layer": b["layer"]}
		var rf: Array = veg_refuse.get(k, [])
		if not rf.is_empty():
			if rf.size() > 2 and bool(rf[2]):
				# the DLL's rows for a block whose tile is not loaded (live_veg.cpp KeepPending): a set is kept; an empty set keeps nothing (the file streams in)
				if (b["remove"] as Array).is_empty():
					row.merge({"file": b["count"], "removed": 0, "unloaded": str(rf[0]), "unchanged": true})
				else:
					row.merge({"file": b["count"], "removed": (b["remove"] as Array).size(), "y": 0, "kept": true, "state": "unloaded", "why": str(rf[0]) + ": kept, applied when the tile streams in"})
					kept_n += 1
			else:
				row["refused"] = rf[0]  # a game without the keeping (or another refusal)
				refused += 1
			rf[1] = int(rf[1]) - 1
			if int(rf[1]) <= 0:
				veg_refuse.erase(k)
		else:
			row.merge({"plan": "first", "file": b["count"], "removed": (b["remove"] as Array).size(), "written": true})
		out.append(row)
	return {"ok": true, "stroke": d["stroke"], "blocks": out, "applied": out.size() - refused - kept_n, "unchanged": 0, "refused": refused, "pending": kept_n, "kept": kept_n, "ms": 0.2}


func test_veg() -> void:
	print("R3 (RL-10): the trees a corridor clears: roads_veg -> veg set -> world vegx 4")
	await fresh()
	check(await until(func() -> bool: return lr.veg.support == "old"), "an old mod (no `veg` command): no trees' stage: " + lr.veg.support)
	w_material = true
	w_veg_blocks = [block(BLOCK_A, [1, 2, 3])]
	var i0: int = wk.reqs.size()
	await edit_a(20.0)
	check(not ops_after(i0).has("roads_veg") and lr.veg.owed and lr.veg.cleared == 0, "nothing of it runs, the corridors stay owed: " + str(ops_after(i0)))
	veg_probe = {"ok": true, "kept": 0, "reapplied": 0, "dropped": 0, "blocks": []}
	lr._known = RoadCheck.hashes(doc)
	lr._new_session()
	check(await until(func() -> bool: return lr.veg.support == "ok" and lr.dll == "ok"), "the mod has it (`veg persist list` answered): " + lr.veg.support)
	check(not lr.veg.owed, "a new session forgets what was owed")

	print("  material_pending: the order is ground, `rl set`, material, `veg set`, then (once quiet) `world vegx 4`; the chip names the stage")
	i0 = wk.reqs.size()
	var l0: int = stub.lines.size()
	var v0: int = stub.count("world vegx 4")
	await edit_a(30.0)
	check(ops_after(i0) == ["roads", "roads_material", "roads_veg", "veg_ack"], "the worker's ops in order (the game's answer is told to it last): " + str(ops_after(i0)))
	var ir := line_index("rl set ", l0)
	var im := line_index("lt apply ", ir)
	var iv := line_index("veg set ", l0)
	check(ir >= 0 and im > ir and iv > im, "the game's lines in order: rl set %d < lt apply (material) %d < veg set %d" % [ir, im, iv])
	check(chip_at.get("veg") == "Live roads: trees pending...", "the chip names the stage: " + str(chip_at.get("veg")))
	var req: Dictionary = wk.ops("roads_veg")[0]
	check(str(req["out"]) == outd and int(req["stroke"]) > 0 and not req.has("stale"), "the request names the out folder and a stroke: " + str(req))
	check(lr.state() == "applied" and lr.chip_text().begins_with("Live roads: road live, ground on 1 patch, material on 1, trees: 3 cleared live, ") and lr.veg.cleared == 3 and not lr.veg.owed,
		"chip: " + lr.chip_text())
	check(veg_sets.size() == 1 and not FileAccess.file_exists(veg_sets[0]), "the payload file is consumed once the game answered")
	check(veg_acks.size() == 1 and veg_acks[0]["result"] == "applied" and veg_acks[0]["layer"] == "417ff8ea" and veg_acks[0]["tile"] == [11, 44, 9],
		"the worker is told what the game did, per block: " + str(veg_acks))
	check(lr.chip_tooltip().contains("3 baked trees and plants are cleared along the new line") and (lr.last.get("stages", {}) as Dictionary).has("veg") and lr.chip_tooltip().contains("trees "),
		"the tooltip says it, and where the time went: " + lr.chip_tooltip().replace("\n", " / "))
	check(stub.count("world vegx 4") == v0, "no `world vegx 4` while the chain runs")
	await step(LiveTerrain.VEG_IDLE_MS + 50)
	check(stub.count("world vegx 4") == v0 + 1 and line_index("world vegx 4", l0) > iv, "`world vegx 4` once, after `veg set` (LiveTerrain.want_vegx)")
	check(last_line("world vegx 4") == "world vegx 4 -12288.0 4096.0 -11776.0 4608.0 -11000.0 4500.0 -10900.0 4600.0",
		"... over the changed area only: the material round's patch and the worker's corridor rect, one command: " + last_line("world vegx 4"))
	lt.want_vegx()
	now_ms += LiveTerrain.VEG_IDLE_MS + 10
	lr._final_busy = true  # (a live feed has its chain in flight)
	await step(0)
	check(stub.count("world vegx 4") == v0 + 1 and lt._veg_due > 0, "`world vegx 4` is due but waits while a feed's chain is in flight: the `veg set` of that chain comes first")
	lr._final_busy = false
	await step(0)
	check(stub.count("world vegx 4") == v0 + 2 and last_line("world vegx 4") == "world vegx 4", "the chain is over: it goes out; a feed that does not know its area gets the whole landscape")
	print("  the rects of vegx: merged, one command, the whole landscape when there are too many or one feed does not know its area")
	check(LiveTerrain.merge_rects([[0.0, 0.0, 10.0, 10.0], [5.0, 5.0, 20.0, 20.0], [100.0, 100.0, 110.0, 110.0], [20.0, 0.0, 30.0, 10.0]]) == [[0.0, 0.0, 30.0, 20.0], [100.0, 100.0, 110.0, 110.0]],
		"overlapping and touching rects become one, the others stay")
	lt.want_vegx([[10.0, 20.0, 5.0, 8.0]])  # (corners in any order)
	check(lt.vegx_line() == "world vegx 4 5.0 8.0 10.0 20.0", "corners in any order: " + lt.vegx_line())
	lt.want_vegx()
	check(lt.vegx_line() == "world vegx 4", "one feed without a rect: the whole landscape, whatever the others sent")
	lt._veg_rects = []
	lt._veg_all = false
	var many: Array = []
	for i in LiveTerrain.VEGX_MAX_RECTS + 1:
		many.append([i * 100.0, 0.0, i * 100.0 + 10.0, 10.0])
	lt.want_vegx(many)
	check(lt.vegx_line() == "world vegx 4", "more rects than the DLL takes (%d): the whole landscape" % LiveTerrain.VEGX_MAX_RECTS)
	lt._veg_rects = []
	lt._veg_all = false
	lt._veg_due = 0

	print("  an undo / a road moved away: the file's list comes back (a set, not a delta)")
	w_veg_blocks = [block(BLOCK_A, [])]
	await edit_a(0.0)
	check(lr.veg.cleared == 0 and lr.veg.back == 1 and lr.chip_text().begins_with("Live roads: road live, ground on 1 patch, material on 1, trees back, "), "restored: " + lr.chip_text())
	check(veg_sets.size() == 2, "the set went to the game")

	print("  `veg persist clear` after a sync, in the one place with `lt persist clear` and `rl forget all`")
	var pc: int = stub.count("veg persist clear")
	lt.after_sync()
	await step(30)
	check(stub.count("veg persist clear") == pc + 1 and lr.veg.cleared == 0 and lr.veg.waiting.is_empty(), "the sync clears the game's kept trees once")
	lt.after_sync()
	await step(30)
	check(stub.count("veg persist clear") == pc + 1, "a second sync with nothing sent: nothing")

	print("  a tile the game has not loaded: the game KEEPS the block (review2 #3): the editor shows it, asks nothing on a timer, and a list at natural moments says when it is applied")
	w_veg_blocks = [block(BLOCK_A, [1, 2, 3]), block(BLOCK_B, [7, 8, 9, 10, 11])]
	w_veg_sent = {}
	veg_refuse = {key_b(): ["stream patch not loaded", 99, true]}
	veg_kept = {rk_b(): "unloaded"}
	var n_rv: int = wk.ops("roads_veg").size()
	var s_kept: int = veg_sets.size()
	await edit_a(31.0)
	check(lr.veg.waiting.has(rk_b()) and lr.veg.kept == 1 and lr.veg.cleared == 3 and not lr.veg.left_over() and lr.veg.tail() == "" and str(veg_acks.back()["result"]) == "kept", "B waits for its stream-in (the worker was told `kept`): cleared %d, waiting %s" % [lr.veg.cleared, str(lr.veg.waiting)])
	check(lr.chip_text().contains("trees: 3 cleared live, the rest waiting for the area to load") and lr.chip_tooltip().contains("not loaded the trees of 1 tile"), "the chip says it: " + lr.chip_text())
	var n_after: int = wk.ops("roads_veg").size()
	var s_after: int = veg_sets.size()
	await step(15000)
	check(wk.ops("roads_veg").size() == n_after and veg_sets.size() == s_after and veg_sets.size() == s_kept + 1, "no poll: nothing is asked again however long it waits (15 s)")
	var l0n: int = stub.count("veg persist list")
	lr.veg.refresh()
	await step(30)
	check(stub.count("veg persist list") == l0n + 1 and lr.veg.waiting.has(rk_b()) and lr.veg.cleared == 3, "a list while the tile is still not loaded: still waiting")
	veg_kept = {rk_b(): "applied"}  # (rl10-trees.md 7.2: `state: applied` once the tile streamed in)
	lr.veg.refresh()
	await step(30)
	check(lr.veg.waiting.is_empty() and lr.veg.cleared == 8 and lr.veg.kept == 0 and str(veg_acks.back()["result"]) == "applied" and str(veg_acks.back()["layer"]) == "4cc36b0f" and lr.chip_text().contains("trees: 8 cleared live") and not lr.chip_text().contains("waiting"),
		"the game applied it when the area streamed in (acked `applied`, the worker counts it): " + lr.chip_text())
	l0n = stub.count("veg persist list")
	lr.veg.refresh()
	await step(30)
	check(stub.count("veg persist list") == l0n, "nothing waits: nothing is asked")
	print("  natural moments ask: the next road edit, and selecting a road")
	veg_refuse = {key_b(): ["stream patch not loaded", 99, true]}
	veg_kept = {rk_b(): "unloaded"}
	w_veg_sent = {}
	await edit_a(32.0)
	check(lr.veg.waiting.has(rk_b()), "waiting again")
	veg_kept = {}  # (dropped by the game: the files changed)
	l0n = stub.count("veg persist list")
	w_veg_blocks = [block(BLOCK_A, [1, 2, 3]), block(BLOCK_B, [7, 8, 9, 10, 11, 12])]
	await edit_a(32.5)
	check(stub.count("veg persist list") > l0n and lr.veg.waiting.has(rk_b()), "a road edit asks the list first (and B's new set is kept again)")
	veg_refuse = {}
	lr._warmed.clear()
	lr._warm_id = ""
	l0n = stub.count("veg persist list")
	map.selection.set_single("rb")
	await step(LiveRoads.COALESCE_MS + 10)
	await until(func() -> bool: return stub.count("veg persist list") > l0n)
	check(stub.count("veg persist list") > l0n and lr.veg.waiting.is_empty(), "selecting a road asks the list: the dropped block is no longer waiting: " + str(lr.veg.waiting))
	map.selection.set_single("")

	print("  the DLL's own rows (rl10-trees.md 7.2, live_veg.cpp KeepPending / KeptJson): one format, read by `kept` / `state` (and `pending` in the list) only")
	var tag := {"stream_lod": 11, "tile": [2, 11, 11], "layer": "4cc36b0f"}
	var kept_row := tag.merged({"file": 1548, "removed": 5, "y": 0, "kept": true, "state": "unloaded", "why": "stream patch not loaded: kept, applied when the tile streams in"})
	var taken_row := tag.merged({"file": 1548, "removed": 0, "unloaded": "stream patch not loaded", "unchanged": true})
	var written_row := tag.merged({"plan": "first", "file": 1548, "removed": 5, "written": true})
	var old_row := tag.merged({"refused": "stream patch not loaded"})
	var guess_row := tag.merged({"refused": "stream patch not loaded (kept for the stream-in)"})  # (the old guess of a refusal text: not read any more)
	check(LiveRoadsVeg._kept(kept_row) and not LiveRoadsVeg._kept(taken_row) and not LiveRoadsVeg._kept(written_row) and not LiveRoadsVeg._kept(old_row) and not LiveRoadsVeg._kept(guess_row),
		"kept: true / state unloaded = kept; the empty set's `unchanged` row, a written row and a refusal (even one that says `kept for`) are not")
	lt.after_sync()
	await step(30)
	w_veg_blocks = [block(BLOCK_A, [1, 2, 3]), block(BLOCK_B, [7, 8, 9, 10, 11])]
	w_veg_sent = {}
	veg_refuse = {key_b(): ["stream patch not loaded", 99, true]}
	veg_kept = {rk_b(): "unloaded"}
	await edit_a(32.6)
	check(lr.veg.waiting.has(rk_b()) and lr.veg.kept == 1 and str(veg_acks.back()["result"]) == "kept", "the DLL's kept row: B waits (acked kept)")
	veg_kept = {rk_b(): "streamed_out"}  # (applied once, its tile is gone again: `state: unloaded` but `pending: false`)
	lr.veg.refresh()
	await step(30)
	check(lr.veg.waiting.is_empty() and lr.veg.kept == 0 and str(veg_acks.back()["result"]) == "applied", "a block applied once whose tile streamed out again is not waiting (`pending: false`): acked applied")
	veg_kept = {rk_b(): "unloaded"}
	w_veg_blocks = [block(BLOCK_A, [1, 2, 3]), block(BLOCK_B, [7, 8, 9, 10, 11, 12])]
	await edit_a(32.7)
	check(lr.veg.waiting.has(rk_b()), "kept again")
	w_veg_blocks = [block(BLOCK_A, [1, 2, 3]), block(BLOCK_B, [])]  # (an undo while its tile is away)
	await edit_a(32.8)
	check(lr.veg.waiting.is_empty() and lr.veg.kept == 0 and str(veg_acks.back()["result"]) == "applied" and not lr.chip_text().contains("waiting"),
		"an empty set on a block that is not loaded keeps nothing (`unchanged` row): not waiting, acked applied: " + lr.chip_text())
	veg_refuse = {}
	veg_kept = {}

	print("  a game that does not keep it (refused `not loaded`, nothing kept): acked `refused` = owed: left to the settle, and the worker sends it with the NEXT road edit, never on a timer")
	lt.after_sync()
	await step(30)
	w_veg_blocks = [block(BLOCK_A, [1, 2, 3]), block(BLOCK_B, [7, 8, 9, 10, 11])]
	w_veg_sent = {}
	veg_refuse = {key_b(): ["stream patch not loaded", 1]}
	await edit_a(33.0)
	check(lr.veg.left_over() and not lr.veg.waiting.has(rk_b()) and lr.veg.cleared == 3 and lr.chip_text().contains(" · rest of the trees at the next settle") and str(veg_acks.back()["result"]) == "refused", "refused, nothing kept (acked `refused`: owed): " + lr.chip_text())
	n_after = wk.ops("roads_veg").size()
	await step(15000)
	check(wk.ops("roads_veg").size() == n_after, "no poll")
	var s_owed: int = veg_sets.size()
	await edit_a(34.0)
	var rq: Dictionary = wk.ops("roads_veg")[wk.ops("roads_veg").size() - 1]
	check(not rq.has("stale") and veg_sets.size() == s_owed + 1 and lr.veg.cleared == 8 and not lr.veg.left_over(), "the next edit's call sends what the worker owes (no `stale` needed); the game takes it: cleared %d" % lr.veg.cleared)

	print("  `stale base`: asked at once (the worker reads that file again), at most MAX_STALE times")
	lt.after_sync()
	await step(30)
	w_veg_blocks = [block(BLOCK_A, [1, 2, 3])]
	w_veg_sent = {}
	veg_refuse = {key_a(): ["stale base: the game holds 1548 records, CRC b8623861; the payload's file 1548, CRC b8623860", 1]}
	n_rv = wk.ops("roads_veg").size()
	var s0: int = veg_sets.size()
	await edit_a(35.0)
	rq = wk.ops("roads_veg")[wk.ops("roads_veg").size() - 1]
	check(wk.ops("roads_veg").size() == n_rv + 2 and rq.get("stale") == [[10, 11, 44, 9]] and veg_sets.size() == s0 + 2, "one stale base: the worker is asked again at once, the game gets the block again: " + str(rq.get("stale")))
	check(lr.veg.cleared == 3 and lr.veg.waiting.is_empty() and not lr.veg.left_over(), "taken the second time")
	lt.after_sync()
	await step(30)
	w_veg_blocks = [block(BLOCK_A, [1, 2, 3])]
	w_veg_sent = {}
	veg_refuse = {key_a(): ["stale base: the game holds other records", 99]}
	s0 = veg_sets.size()
	await edit_a(36.0)
	check(veg_sets.size() == s0 + LiveRoadsVeg.MAX_STALE and lr.veg.left_over() and lr.veg.cleared == 0 and lr.chip_text().contains(" · rest of the trees at the next settle"),
		"three stale bases and it gives up (%d sets): %s" % [veg_sets.size() - s0, lr.chip_text()])
	veg_refuse = {}

	print("  the whole `veg set` fails: a timeout leaves its blocks owed (the next road edit sends them); the gate and an old mod are said")
	lt.after_sync()
	await step(30)
	w_veg_blocks = [block(BLOCK_A, [1, 2, 3])]
	w_veg_sent = {}
	veg_set_fail = {"ok": false, "error": "timeout"}
	await edit_a(37.0)
	check(lr.veg.left_over() and lr.veg.why == "the game did not answer" and lr.veg.support == "ok" and lr.veg.cleared == 0 and str(veg_acks.back()["result"]) == "refused", "a timeout: every block acked `refused` (owed), supported still: " + lr.veg.why)
	veg_set_fail = {}
	var s_to: int = veg_sets.size()
	await edit_a(38.0)
	check(veg_sets.size() == s_to + 1 and not lr.veg.left_over() and lr.veg.cleared == 3 and lr.veg.why == "", "the next road edit sends the owed block: " + str(lr.veg.cleared))
	lt.after_sync()
	await step(30)
	w_veg_blocks = [block(BLOCK_A, [1, 2, 3])]
	w_veg_sent = {}
	veg_set_fail = {"ok": false, "error": "live vegetation writes are off: set [live_veg] apply=1 in jc3mod.ini"}
	await edit_a(39.0)
	check(lr.veg.support == "gate" and lr.veg.why.contains("apply=1") and lr.chip_text().ends_with(" · rest of the trees at the next settle"), "the game switched live trees off itself: nothing is asked again, said: " + lr.chip_text())
	check(lr.chip_tooltip().contains("live trees are switched off in the game") and not lr.chip_tooltip().contains("Enable in game"), "the tooltip has the one quiet line, nothing to click: " + lr.chip_tooltip().replace("\n", " / "))
	n_rv = wk.ops("roads_veg").size()
	await edit_a(40.0)
	check(wk.ops("roads_veg").size() == n_rv, "no trees' stage while the game has them off (no wasted worker time)")
	veg_set_fail = {}
	lr._known = RoadCheck.hashes(doc)
	lr.set_enabled(false)  # (Live roads off and on: a new session asks the game again, what a reconnect does too)
	lr.set_enabled(true)
	check(await until(func() -> bool: return lr.veg.support == "ok"), "a new session asks the game again: live trees again")

	print("  a failing worker only says why; a released worker keeps the corridors owed; the worker's `rest_at_settle` shows")
	lt.after_sync()
	await step(30)
	w_veg_fail = true
	w_graph = "reload"
	i0 = wk.reqs.size()
	await edit_a(38.0)
	check(lr.veg.why.begins_with("worker: ") and ops_after(i0).has("roads_graph") and lr.state() == "applied", "a broken op does not stop the graph: " + lr.veg.why)
	w_veg_fail = false
	w_graph = null
	w_veg_settle = "a build is replacing the ground files"
	n_rv = wk.ops("roads_veg").size()
	var s1: int = veg_sets.size()
	await edit_a(39.0)
	check(wk.ops("roads_veg").size() == n_rv + 1 and veg_sets.size() == s1 and lr.veg.owed and lr.veg.why == "", "released: no payload, still owed, no reason on the chip")
	w_veg_settle = null
	w_veg_rest = true
	w_veg_blocks = [block(BLOCK_A, [1, 2, 3])]
	w_veg_sent = {}
	await edit_a(40.0)
	check(not lr.veg.owed and lr.veg.rest and lr.chip_text().contains("trees: 3 cleared live") and lr.chip_text().contains(" · rest of the trees at the next settle"), "rest at the settle: " + lr.chip_text())
	check(lr.chip_tooltip().contains("come back with the settle"), "the tooltip says what comes back")
	w_veg_rest = false

	print("  a build in the way: the stage does not start, the chain ends, the corridors stay owed")
	lt.after_sync()
	await step(30)
	var held_now := [true]
	lt.building = func() -> bool: return held_now[0]
	lr._final_busy = true
	lr.veg.owed = true
	n_rv = wk.ops("roads_veg").size()
	lr._veg_stage({"material_pending": true})
	check(not lr._final_busy and lr.veg.owed and wk.ops("roads_veg").size() == n_rv, "a build began: no `roads_veg`, the corridors stay owed for the next final")
	held_now[0] = false
	lt.building = Callable()

	print("  RL-9: junction models: the chip words")
	lt.after_sync()
	await step(30)
	lt.settle_pending = false
	w_material = false
	w_veg_blocks = []
	rl_set_reply = {"ok": true, "stroke": 1, "applied": [{"oid": "0123456789ab", "n": 8, "regen": "near"}, {"oid": "ba9876543210", "kind": "junction", "bones": 19, "show": true}], "refused": [], "ms": 0.1}
	await edit_a(42.0)
	check(int(lr.last["roads"]) == 1 and int(lr.last["junctions"]) == 1 and lr.chip_text().begins_with("Live roads: road live, junction live, ground on 1 patch, "), "a junction applied with the road: " + lr.chip_text())
	rl_set_reply = {"ok": true, "stroke": 1, "applied": [], "refused": [{"oid": "ba9876543210", "kind": "junction", "reason": "bone_count:25!=19"}], "ms": 0.1}  # (the DLL's real string: the numbers follow a colon)
	await edit_a(43.0)
	check(lr.chip_text() == "Live roads: refused (the junction model has another number of arms) · ▶ Play rebuilds it" and LiveRoadsText.refusal("not_junction:CBuildingObject") == "the game has no junction there"
		and not lr.junction_gate, "refusals in words, with the DLL's real strings: " + lr.chip_text())
	check(lr.chip_tooltip().contains("ba9876543210") == false and lr.chip_tooltip().contains("Details: bone_count:25!=19"), "the raw text is in the details: " + lr.chip_tooltip().replace("
", " / "))
	rl_set_reply = {}
	w_junctions_settle = [{"oid": "ba9876543210", "why": "junction appears at (10, 20)"}, {"oid": "00aa", "why": "model change: junction_t_12_12_001 -> junction_x_12"}]
	lt.settle_pending = false
	await edit_a(44.0)
	check(lr.junction_n == 2 and lr.chip_text().contains(" · 2 junctions at the next settle"), "junctions that cannot follow: counted, on the chip: " + lr.chip_text())
	check(lr.chip_tooltip().contains("2 junction models cannot follow live (a junction appears where the build has none, the junction needs another model); they come with the next settle"), "the tooltip gives the reasons in words: " + lr.chip_tooltip().replace("\n", " / "))
	check(LiveRoadsText.junctions([[1.0, 2.0]]) == "it needs the build" and LiveRoadsText.junctions([]) == "it needs the build" and LiveRoadsText.junction("cell change: another LOD 12 cell") == "the junction moves into another part of the world",
		"other shapes of the entry read well")
	w_junctions_settle = []
	await edit_a(45.0)
	check(lr.junction_n == 0 and not lr.chip_text().contains("junction"), "the next final that has none clears it: " + lr.chip_text())
	lt.after_sync()
	check(lr.junction_n == 0 and lr.junction_why == "", "a sync clears the junction words")

	print("  review2 #4: a game that switched live junctions off itself refuses every junction row `off`: the road is live, the junction waits for the settle, nothing to click")
	var off_row := {"oid": "ba9876543210", "kind": "junction", "reason": "off"}
	rl_set_reply = {"ok": true, "stroke": 1, "applied": [{"oid": "0123456789ab", "n": 8, "regen": "near"}], "refused": [off_row], "ms": 0.1}
	await edit_a(46.0)
	check(lr.junction_gate and lr.state() == "applied" and (lr.last["refused"] as Array).is_empty() and lr.chip_text().ends_with(" · junctions follow at the next settle") and not lr.chip_text().contains("Enable"),
		"the road is live, the junction models wait for the settle, and the chip names no switch to flip: " + lr.chip_text())
	check(lr.chip_tooltip().contains("Junction models follow at the next settle: the game has live junctions switched off itself") and not lr.chip_tooltip().contains("Enable in game"), "the tooltip has the one quiet line: " + lr.chip_tooltip().replace("
", " / "))
	var acks: Array = wk.ops("ack")
	check(not acks.is_empty() and (acks.back()["oids"] as Array).has("ba9876543210") and acks.back()["ok"] == false, "the worker is told the game did not take that junction (it sends it again with the next op for that road): " + str(acks.slice(-1)))
	rl_set_reply = {"ok": true, "stroke": 1, "applied": [], "refused": [off_row], "ms": 0.1}
	await edit_a(47.0)
	check(lr.state() == "applied" and lr.junction_gate and not lr.chip_text().contains("refused"), "only junction rows refused `off`: not a refusal of the road: " + lr.chip_text())
	check(LiveRoadsText.refusal("off") == "junctions are switched off in the game", "and the word, if it is shown anywhere")
	rl_set_reply = {}
	await edit_a(48.0)
	check(lr.junction_gate and not lr.chip_text().contains("junctions follow"), "an edit without junction rows does not say it again: " + lr.chip_text())
	rl_set_reply = {"ok": true, "stroke": 1, "applied": [{"oid": "0123456789ab", "n": 8, "regen": "near"}, {"oid": "ba9876543210", "kind": "junction", "bones": 19, "show": true}], "refused": [], "ms": 0.1}
	await edit_a(49.0)
	check(not lr.junction_gate and int(lr.last["junctions"]) == 1 and lr.chip_text().contains("junction live"), "a game that has live junctions on again takes the junction with the next edit: " + lr.chip_text())
	rl_set_reply = {}
	lt.queue_free()
	lr.queue_free()
	ctx.link.queue_free()


# --- R2a: the roads location files the game already holds (RL doc 3.1, build/rl47/fix_plan2.md) ----------------

func test_held() -> void:
	print("R2a (RL doc 3.1): the roads location files the game already holds exactly are named to the sync plan: no reload, no blink")
	await fresh()
	check(await until(func() -> bool: return lr.dll == "ok"), "`rl status` answered")
	var path := "locations/world_locations/jc3mod_island/island_roads.nl"
	var sha := "cd".repeat(20)
	rl_status_reply = {"ok": true, "0123456789ab": {"live": "dd4dd119", "kept": "dd4dd119", "state": "live"}}
	held_reply = {"ok": true, "live": {path: sha}, "reload": {"locations/world_locations/jc3mod_island/other.nl": "a piece was not sent live"}, "ms": 3.0}
	var seen: Array = []
	var n_status: int = stub.count("rl status")
	lr.ask_held("C:/build/x", func() -> void: seen.append(true))
	check(await until(func() -> bool: return seen.size() == 1), "the answer comes, and `done` is called once")
	check(stub.count("rl status") == n_status + 1 and stub.lines[line_index("rl status", maxi(stub.lines.size() - 6, 0))] == "rl status", "`rl status` goes over the link with no OIDs (every kept piece)")
	var req: Dictionary = wk.ops("roads_held")[wk.ops("roads_held").size() - 1]
	check(req["build"] == "C:/build/x" and req["status"] == {"ok": true, "0123456789ab": {"live": "dd4dd119", "kept": "dd4dd119", "state": "live"}}, "the worker gets the new build's folder and the `rl status` reply literally: " + str(req).left(160))
	check(lr.held_live == {path: sha} and lr.held_reload.size() == 1, "the files the game holds, and the one it wants reloaded")
	check(lr.plan_args() == ["--live", "%s=%s" % [path, sha]], "the plan gets `--live PATH=SHA1`: " + str(lr.plan_args()))
	lr.graph_sha1 = "ab".repeat(20)
	check(lr.plan_args() == ["--live", "global/roadgraph.roadgraphc=" + "ab".repeat(20), "--live", "%s=%s" % [path, sha]], "next to the graph's: " + str(lr.plan_args()))
	lr.graph_sha1 = ""

	print("  any doubt: nothing is held, every file reloads, and the flow goes on")
	held_reply = {"ok": false, "error": "unknown op"}  # (an old worker)
	seen.clear()
	lr.ask_held("C:/build/x", func() -> void: seen.append(true))
	check(await until(func() -> bool: return seen.size() == 1) and lr.held_live.is_empty() and lr.plan_args().is_empty(), "an old worker: no extra `--live`, done is called")
	held_reply = {"ok": false, "error": "RuntimeError: the build has no manifest"}
	seen.clear()
	lr.ask_held("C:/build/x", func() -> void: seen.append(true))
	check(await until(func() -> bool: return seen.size() == 1) and lr.held_live.is_empty(), "a worker error: nothing held, done is called")
	held_reply = {"ok": true, "live": {path: sha}, "reload": {}, "ms": 1.0}
	rl_status_reply = {"ok": false, "error": "live road writes are off"}
	var n_held: int = wk.ops("roads_held").size()
	seen.clear()
	lr.ask_held("C:/build/x", func() -> void: seen.append(true))
	check(await until(func() -> bool: return seen.size() == 1) and wk.ops("roads_held").size() == n_held and lr.held_live.is_empty(), "the game cannot say what it holds (`rl status` not ok): the worker is not even asked")
	rl_status_reply = {"ok": true}
	lr.dll = "old"
	n_status = stub.count("rl status")
	seen.clear()
	lr.ask_held("C:/build/x", func() -> void: seen.append(true))
	check(seen.size() == 1 and stub.count("rl status") == n_status and lr.held_live.is_empty(), "an old mod: nothing is asked, done at once")
	lr.dll = "ok"
	lr.held_live = {path: sha}
	lt.after_sync()
	check(lr.held_live.is_empty() and lr.plan_args().is_empty(), "after the sync (the plan has run) nothing is held any more")

	check(not PlayFlow.before_plan(null, "bd", {"args": []}, []).is_valid(), "no map (no road service): the plan job has no such step")


## A bundle of two pieces as the worker names it (its file exists).
func bundle(n: int, loc: String, stand_in := false) -> Dictionary:
	var file := outd.path_join("roads_%d.ee" % n)
	FileAccess.open(file, FileAccess.WRITE).store_string("SARC")
	return {"loc": loc, "bundle": "editor/live/p0/roads_%d.ee" % n, "file": file, "oids": ["aa%010d" % n, "bb%010d" % n], "stand_in": stand_in}


func test_new_road() -> void:
	print("A new road shows its surface at once: its pieces are made in the game as objects (`lo add`), before the settle")
	await fresh()
	lr.dropzone = _tmp().path_join("dropzone")
	const LOC := "locations/world_locations/jc3mod_island/island_roads"
	var b1 := bundle(1, LOC)
	w_objects = {"rm": [], "rows": [{"title": LOC, "lo": [0.0, 1.0, 2.0], "hi": [10.0, 11.0, 12.5], "near": 600.0, "far": 1100.0, "built": true}], "new": [], "add": [b1]}
	worker_no_pieces = true
	doc.begin_interaction("Draw road")
	var id: String = doc.add_entity("road", "ent_island", {"name": "New", "closed": false, "segments": 1, "points": [[0.0, 10.0, 200.0], [100.0, 10.0, 200.0]]})
	doc.end_interaction()
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return lr.state() == "applied"), "the round ends applied: " + lr.chip_text())
	var req: Dictionary = roads_reqs(false)[-1]
	check(req["changed"] == [id] and req["bundles"] == {"dir": lr.dropzone, "path": LiveSpawn.bundle_folder(doc)}, "the final request says where the game reads new pieces from: " + str(req.get("bundles")))
	var i := line_index("lt apply ")
	var j := line_index("world locbox ", i)
	var k := line_index("lo add ", j)
	check(i >= 0 and j > i and k > j, "the ground, then the location's extent, then the pieces (%d, %d, %d)" % [i, j, k])
	check(stub.lines[j] == "world locbox %s 0.00 1.00 2.00 10.00 11.00 12.50 600.0 1100.0" % LOC, str(stub.lines[j]))
	check(stub.lines[k] == "lo add %s %s keep replace each tag=live_roads" % [LOC, b1["bundle"]], str(stub.lines[k]))
	check(not FileAccess.file_exists(str(b1["file"])), "the bundle was consumed")
	check(lr.objects.size() == 2 and lr.chip_text().begins_with("Live roads: road live") and "New road: 2 pieces made" in lr.chip_tooltip(), lr.chip_text() + " / " + lr.chip_tooltip())
	check(lt.settle_pending, "the files follow with the settle")

	print("  the settle asks what the game shows of them; the sync's files take over")
	rl_status_reply = {"ok": true, "0123456789ab": {"live": "dd4dd119", "kept": "dd4dd119"}}
	rl_status_of = {"aa0000000001": {"live": "11111111", "kept": null}, "bb0000000001": {"live": "22222222", "kept": null}}
	held_reply = {"ok": true, "live": {LOC + ".nl": "cd".repeat(20)}, "reload": {}}
	var seen: Array = []
	lr.ask_held("C:/build/x", func() -> void: seen.append(true))
	check(await until(func() -> bool: return seen.size() == 1), "answered")
	var st: Dictionary = wk.ops("roads_held")[-1]["status"]
	check(st == ({"ok": true, "0123456789ab": {"live": "dd4dd119", "kept": "dd4dd119"}} as Dictionary).merged(rl_status_of), "the worker hears of the kept edits and of every made piece: " + str(st))

	print("  an edit that has no live part for a road of the build makes a new road's pieces again; removed: they go")
	var n: int = roads_reqs(false).size()
	doc.set_property(id, "wear_seed", 7)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return roads_reqs(false).size() == n + 1) and roads_reqs(false)[-1]["changed"] == [id], "its wear seed: a final request")
	await until(func() -> bool: return lr.state() == "applied")
	n = roads_reqs(false).size()
	doc.set_property("ra", "wear_seed", 7)
	await step(LiveRoads.COALESCE_MS + 10)
	check(roads_reqs(false).size() == n, "a built road's: only the settle")
	w_objects = {"rm": b1["oids"], "rows": [], "new": [], "add": []}
	doc.remove_entity(id)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return line_index("lo rm aa") >= 0), "removed: `lo rm` of its pieces")
	check(last_line("lo rm") == "lo rm " + " ".join(PackedStringArray(b1["oids"])), last_line("lo rm"))
	check(await until(func() -> bool: return lr.objects.is_empty()), "nothing of it is left")
	await until(func() -> bool: return lr.state() == "applied")

	print("  the game does not make them")
	doc.undo("layer:ent_island")
	w_objects = {"rm": [], "rows": [], "new": [], "add": [bundle(2, LOC)]}
	lo_add_reply = {"ok": false, "error": "lo add: unknown option 'each' (options: ...)"}
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return str(lr.last.get("not_made", "")) != ""), "said")
	check(await until(func() -> bool: return not wk.ops("ack").is_empty()) and wk.ops("ack")[-1]["oids"] == ["aa0000000002", "bb0000000002"], "the worker hears that the game does not have them")
	check("the new road's surface at the next settle" in lr.chip_text() and GameLink.OLD_MOD_SHORT in lr.chip_tooltip(), lr.chip_text() + " / " + lr.chip_tooltip())
	lo_add_reply = {"ok": true, "pending": true, "keys": [], "regs": []}
	w_objects = {"rm": [], "rows": [], "new": [], "add": [bundle(3, LOC)]}
	var pts: Array = (doc.get_prop(id, "points") as Array).duplicate(true)
	pts[0] = Vector3(-10, 10, 200) if pts[0] is Vector3 else [-10.0, 10.0, 200.0]
	doc.set_property(id, "points", pts)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return int(lr.last.get("made_later", 0)) == 2), "their area is not loaded: the game makes them later")
	check("new road waits for the area to load" in lr.chip_text(), lr.chip_text())
	check(last_line("lo rm") == "lo rm aa0000000002 bb0000000002", "what the refused one may have left goes: " + last_line("lo rm"))

	print("  the area is loaded again and the game cannot make them there: said, the settle brings them")
	lr.last["not_made"] = ""
	lr.last["made_later"] = 0
	ctx.link._on_event({"ev": "lo", "what": "readd", "ok": false, "reg": 1, "tag": "some_prop", "error": "x"})
	check(str(lr.last["not_made"]) == "", "another object's: not a road's")
	ctx.link._on_event({"ev": "lo", "what": "readd", "ok": false, "reg": 2, "tag": "live_roads", "error": "nothing added"})
	check(str(lr.last["not_made"]) == "nothing added" and lt.settle_pending and "did not come back" in lr.settle_why, str(lr.last["not_made"]) + " / " + lr.settle_why)

	print("  the layer's first road: a live location holds it until the sync brings the real one")
	lo_add_reply = {"ok": true, "added": 2, "regs": []}
	const LIVE := "locations/world_locations/jc3mod_live/roads_0123456789ab"
	var nl := outd.path_join("standin.nl")
	var row := outd.path_join("standin.locadd.bin")
	for f: String in [nl, row]:
		FileAccess.open(f, FileAccess.WRITE).store_string("x")
	w_objects = {"rm": [], "rows": [], "new": [{"title": LIVE, "file": nl, "locadd": row}], "add": [bundle(4, LIVE, true)]}
	pts = pts.duplicate(true)
	pts[0] = Vector3(-20, 10, 200) if pts[0] is Vector3 else [-20.0, 10.0, 200.0]
	doc.set_property(id, "points", pts)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return line_index("lo add " + LIVE) >= 0), "made there")
	check(line_index("world locadd " + row) >= 0 and line_index("world locadd " + row) < line_index("lo add " + LIVE), "its index row goes first")
	check(last_line("lo add").ends_with("tag=" + LIVE), last_line("lo add"))
	await until(func() -> bool: return lr.state() == "applied")
	check(FileAccess.file_exists(nl) and not FileAccess.file_exists(row), "the location's file stays while it is in use")
	check(lr.plan_args().slice(-2) == ["--stand-in", LIVE], str(lr.plan_args()))
	lt.after_sync()
	check(await until(func() -> bool: return line_index("world locenable %s 0" % LIVE) >= 0) and not FileAccess.file_exists(nl), "after the sync it is gone")
	check(line_index("lo forget tag=live_roads") >= 0, "and the game forgets the pieces the files hold now")
	check(lr.objects.is_empty() and lr.plan_args().is_empty(), "nothing is remembered: " + str(lr.plan_args()))

	print("  a new session: the ones an earlier one made go, the road is made again")
	w_objects = {"rm": [], "rows": [], "new": [], "add": [bundle(5, LOC)]}
	pts = pts.duplicate(true)
	pts[0] = Vector3(-30, 10, 200) if pts[0] is Vector3 else [-30.0, 10.0, 200.0]
	doc.set_property(id, "points", pts)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return lr.objects.size() == 2), "made")
	await until(func() -> bool: return lr.state() == "applied")
	n = roads_reqs(false).size()
	var acks: int = wk.ops("ack").size()
	lr.set_enabled(false)
	w_objects = {"rm": [], "rows": [], "new": [], "add": [bundle(5, LOC)]}
	lr.set_enabled(true)
	await step(LiveRoads.COALESCE_MS + 10)
	check(line_index("lo rm tag=live_roads") >= 0 and wk.ops("ack").size() == acks + 1, "taken away, the worker hears it")
	check(await until(func() -> bool: return roads_reqs(false).size() == n + 1 and lr.objects.size() == 2), "and made again")


## objects.json of a folder with these roads: {id: [piece oid]} ("" = a rail's).
func objects_json(path: String, roads: Dictionary) -> void:
	const LOC := "locations/world_locations/jc3mod_island/island_roads"
	var ents := {"ent_prop": {"kind": "prop", "location": LOC, "oid": "ee0000000001"}}
	for id: String in roads:
		ents[id] = {"kind": "rail" if id == "rail" else "road", "location": LOC, "objects": (roads[id] as Array).map(func(o: String) -> Dictionary: return {"oid": o, "class": "CRoadObject"})}
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	FileAccess.open(path, FileAccess.WRITE).store_string(JSON.stringify({"format": "jc3-objects", "version": 1, "entities": ents, "by_oid": {}}))


func test_deleted_road() -> void:
	print("A road of the build that is deleted goes out of the game with the ground of the settle, not with its files seconds later")
	await fresh()
	check(await until(func() -> bool: return lr.dll == "ok"), "`rl status` answered")
	const LOC := "locations/world_locations/jc3mod_island/island_roads"
	var inst := _tmp().path_join("inst")
	var bd := _tmp().path_join("bd")
	objects_json(inst.path_join("objects.json"), {"ra": ["aa0000000001"], "rb": ["bb0000000001", "bb0000000002"], "gone": ["cc0000000001", "cc0000000002"], "rail": ["dd0000000001"]})
	objects_json(bd.path_join("out/objects.json"), {"ra": ["aa0000000001"], "rb": ["bb0000000001"]})
	var seen: Array = []
	var done := func() -> void: seen.append(stub.lines.size())
	var n: int = stub.lines.size()
	lr.take_deleted(done, inst, bd)
	check(seen.is_empty(), "it waits for the game")
	check(await until(func() -> bool: return seen.size() == 1), "answered, once")
	check(stub.lines.slice(n).filter(func(l: String) -> bool: return l.begins_with("lo rm")) == ["lo rm cc0000000001 cc0000000002"],
		"the pieces of the road that is gone, in one line; not the piece a road that stays has no more (what replaces it comes with the files), no rail, no prop: " + str(stub.lines.slice(n)))
	lt.begin_settle()
	lt.end_settle(true)
	n = stub.lines.size()
	await step(20)
	check(stub.lines.slice(n).filter(func(l: String) -> bool: return l.begins_with("reload locations")).is_empty(), "the sync came: nothing to bring back")

	print("  the install fails")
	lt.begin_settle()
	lr.take_deleted(done, inst, bd)
	check(await until(func() -> bool: return seen.size() == 2), "taken out")
	lt.end_settle(false)
	n = stub.lines.size()
	for i in 3:
		await step(20)
	check(stub.lines.slice(n).filter(func(l: String) -> bool: return l.begins_with("reload locations")).is_empty(), "the project does not have it: it stays away")
	objects_json(inst.path_join("objects.json"), {"ra": ["aa0000000001"], "rb": ["bb0000000001"]})
	objects_json(bd.path_join("out/objects.json"), {"rb": ["bb0000000001"]})
	lt.begin_settle()
	lr.take_deleted(done, inst, bd)
	check(await until(func() -> bool: return seen.size() == 3) and last_line("lo rm") == "lo rm aa0000000001", "a road the project has again (an undo while the install ran)")
	n = stub.lines.size()
	await step(20)
	check(line_index("reload locations", n) < 0, "while the install runs the files are not the game's yet")
	lt.end_settle(false)
	check(await until(func() -> bool: return line_index("reload locations " + LOC, n) >= 0), "it failed: the game loads the location from the files it has")
	check(await until(func() -> bool: return lr.dll == "ok"), "...and is asked again what it holds")
	n = stub.lines.size()
	for i in 3:
		await step(20)
	check(line_index("reload locations", n) < 0, "once")

	print("  nothing to do: the flow goes on at once")
	n = stub.lines.size()
	seen.clear()
	lr.take_deleted(done, inst, inst)  # (no out/objects.json there)
	lr.take_deleted(done, _tmp().path_join("nowhere"), bd)
	lr.dll = "old"
	lr.take_deleted(done, inst, bd)
	lr.dll = "ok"
	check(seen.size() == 3 and stub.lines.size() == n, "a build or an install without its list, an old mod: the roads go with the files, as before")


# --- the gesture: a point before the start / after the end (works without the game) ---------------

func test_extension_gesture() -> void:
	print("RL-5: Shift+click beyond an open end adds a point there (no game)")
	await fresh(false)
	map.selection.set_single("ra")
	var h: ShapeHandles = map.handles
	var steps := doc.history(S).undo_steps.size()
	check(h.extension_at("ra", sp(220, 0)).get("end") == "end" and h.extension_at("ra", sp(-20, 0)).get("end") == "start", "beyond the end / beyond the start")
	check(h.extension_at("ra", sp(150, 40)).is_empty() and h.extension_at("ra", sp(300, 0)).is_empty(), "not beside the line, not too far away")
	check(h.ghost_at("ra", false).is_equal_approx(sp(200, 0) + Vector2(ShapeHandles.GHOST_PX, 0)), "the \"+\" ghost sits beyond the end along the line")
	doc.set_property("ra", "junctions", [{"at": "start", "to": {"road": "B", "point": 0}}, {"at": "end", "to": {"road": "B", "point": "end"}}], false)
	doc.set_property("rb", "junctions", [{"at": "start", "to": {"road": "A", "point": "end"}}, {"at": "end", "to": {"road": "A", "point": 1}}], false)
	steps = doc.history(S).undo_steps.size()
	mouse(sp(220, 0), true, true)
	mouse(sp(220, 0), false, true)
	var p := pts_of("ra")
	check(p.size() == 4 and absf(float(p[3][0]) - 220.0) < 0.05 and absf(float(p[3][2])) < 0.05 and is_equal_approx(float(p[3][1]), 14.0),
		"a point after the end, at the click, the end's height: " + str(p[p.size() - 1]))
	check(doc.history(S).undo_steps.size() == steps + 1, "one undo step")
	var ja: Array = doc.get_prop("ra", "junctions")
	check(ja.size() == 2 and ja[0]["at"] == "start" and ja[1]["at"] == 2 and ja[1]["to"]["point"] == "end",
		"the join that sat on the old end stays on it (now point 2); the new end is free: " + str(ja))
	var jb: Array = doc.get_prop("rb", "junctions")
	check(jb[0]["to"]["point"] == 2 and jb[1]["to"]["point"] == 1, "B's joins that named A's end / point 1 follow: " + str(jb))
	doc.undo(S)
	check(pts_of("ra").size() == 3 and doc.get_prop("ra", "junctions")[1]["at"] == "end" and doc.get_prop("rb", "junctions")[0]["to"]["point"] == "end",
		"one undo takes the point and every junction edit back")
	doc.redo(S)
	mouse(sp(-20, 0), true, true)
	mouse(sp(-20, 0), false, true)
	p = pts_of("ra")
	check(p.size() == 5 and absf(float(p[0][0]) + 20.0) < 0.05 and is_equal_approx(float(p[0][1]), 10.0), "a point before the start, the start's height: " + str(p[0]))
	ja = doc.get_prop("ra", "junctions")
	check(ja[0]["at"] == 1 and ja[1]["at"] == 3, "the start's join is point 1 now, the end's join 3: " + str(ja))
	jb = doc.get_prop("rb", "junctions")
	check(jb[0]["to"]["point"] == 3 and jb[1]["to"]["point"] == 2, "B's joins moved by one: " + str(jb))
	# a click on another entity (a road crossing beyond the end) is not an extension: it toggles the selection as before
	doc.load_entity("road", "rc", "ent_island", {"name": "C", "pos": Vector2(0, 0), "closed": false, "segments": 1,
		"points": [[250.0, 14.0, -20.0], [250.0, 14.0, 20.0]]})
	var n := pts_of("ra").size()
	map.selection.set_single("ra")
	mouse(sp(250, 0), true, true)
	mouse(sp(250, 0), false, true)
	check(pts_of("ra").size() == n and map.selection.has("rc"), "Shift+click on another road beyond the end adds IT to the selection")
	# ... unless the click is on a point it can join: the end lands on it and joins
	map.selection.set_single("ra")
	doc.set_property("ra", "junctions", Absent.instance, false)
	mouse(sp(250, 20) + Vector2(4, 3), true, true)
	mouse(sp(250, 20) + Vector2(4, 3), false, true)
	p = pts_of("ra")
	var jn: Array = doc.get_prop("ra", "junctions") if doc.get_prop("ra", "junctions") is Array else []
	check(p.size() == n + 1 and absf(float(p[p.size() - 1][0]) - 250.0) < 0.05 and absf(float(p[p.size() - 1][2]) - 20.0) < 0.05
		and jn.size() == 1 and jn[0]["at"] == "end" and jn[0]["to"]["road"] == "C" and jn[0]["to"]["point"] == 1, "a Shift+click on C's point joins the new end to it: " + str(jn))
	# a closed road has no ends; a river (open curve) grows as well
	doc.set_property("rc", "closed", true, false)
	map.selection.set_single("rc")
	check(h.extension_at("rc", sp(270, 0)).is_empty() and h.ghost_at("rc", false) == Vector2.INF, "a closed road has no ends to extend")
	doc.load_entity("river", "rv", "ent_island", {"name": "rv", "pos": Vector2(0, 0), "closed": false, "points": [[0.0, 5.0, 200.0], [50.0, 5.0, 220.0], [100.0, 5.0, 200.0]]})
	map.selection.set_single("rv")
	mouse(sp(125, 190), true, true)
	mouse(sp(125, 190), false, true)
	check(pts_of("rv").size() == 4, "any open curve can be extended, not only roads")
	print("  a plain press on the \"+\" ghost extends and grabs the new end (as in the game)")
	map.selection.set_single("rv")
	var gend := h.ghost_at("rv", false)
	var n_rv := pts_of("rv").size()
	var steps_rv := doc.history(S).undo_steps.size()
	mouse(gend + Vector2(ShapeHandles.GHOST_HIT_PX + 6, 0), true)
	mouse(gend + Vector2(ShapeHandles.GHOST_HIT_PX + 6, 0), false)
	check(pts_of("rv").size() == n_rv, "a plain press beside the ghost adds nothing")
	map.selection.set_single("rv")  # (the press beside the ghost was a click on nothing: it deselected)
	mouse(gend + Vector2(4, 3), true)
	check(pts_of("rv").size() == n_rv + 1 and h.drag_index == n_rv, "a plain press on the ghost adds the point and grabs it (drag_index %d)" % h.drag_index)
	var new_w := Curves.world_points(doc, "rv")[n_rv]
	check(map.world_to_screen(new_w).distance_to(gend) < 0.6, "at the ghost's place")
	move(gend + Vector2(60, 25))
	mouse(gend + Vector2(60, 25), false)
	check(pts_of("rv").size() == n_rv + 1 and map.world_to_screen(Curves.world_points(doc, "rv")[n_rv]).distance_to(gend + Vector2(60, 25)) < 2.0,
		"dragging goes on from there: the new end follows the mouse")
	check(doc.history(S).undo_steps.size() == steps_rv + 2, "the extension and the move are two undo steps")
	map.selection.set_single("ra")
	check(h.ghost_hit("rc", sp(270, 0)).is_empty(), "a closed road has no ghost to press")
	print("  a plain press on the \"+\" between two points inserts a point there and grabs it; Delete on a point removes it")
	doc.load_entity("road", "rm", "ent_island", {"name": "rm", "pos": Vector2(0, 0), "closed": false, "points": [[0.0, 5.0, 320.0], [300.0, 5.0, 320.0], [600.0, 5.0, 320.0], [601.0, 5.0, 320.0]]})
	map.selection.set_single("rm")
	var mids := h.mid_ghosts("rm")
	check(mids.size() == 2 and int(mids[0][0]) == 0 and int(mids[1][0]) == 1, "one \"+\" per edge with room for it (%d)" % mids.size())
	check((mids[0][1] as Vector2).is_equal_approx((sp(0, 320) + sp(300, 320)) * 0.5), "in the middle of the edge")
	check(h.mid_ghosts("rc").size() == pts_of("rc").size(), "a loop has one on the closing edge too")
	var m0: Vector2 = mids[0][1]
	var steps_rm := doc.history(S).undo_steps.size()
	mouse(m0 + Vector2(0, ShapeHandles.MID_HIT_PX + 6), true)
	mouse(m0 + Vector2(0, ShapeHandles.MID_HIT_PX + 6), false)
	check(pts_of("rm").size() == 4, "a plain press beside the \"+\" adds nothing")
	map.selection.set_single("rm")
	mouse(m0 + Vector2(3, 2), true)
	check(pts_of("rm").size() == 5 and h.drag_index == 1, "a plain press on the \"+\" adds the point between the two and grabs it (drag_index %d)" % h.drag_index)
	check(map.world_to_screen(Curves.world_points(doc, "rm")[1]).distance_to(m0) < 0.6, "at the \"+\"'s place")
	move(m0 + Vector2(20, 45))
	mouse(m0 + Vector2(20, 45), false)
	check(pts_of("rm").size() == 5 and map.world_to_screen(Curves.world_points(doc, "rm")[1]).distance_to(m0 + Vector2(20, 45)) < 2.0, "dragging goes on from there")
	check(doc.history(S).undo_steps.size() == steps_rm + 2, "the insert and the move are two undo steps")
	var size_was := map.size
	map.size = Vector2(4000, 4000)
	check(not h.delete_hovered(sp(150, 900)), "Delete away from the points is not for us")
	check(h.delete_hovered(map.world_to_screen(Curves.world_points(doc, "rm")[1])) and pts_of("rm").size() == 4 and doc.has_entity("rm"), "Delete on a point removes that point, not the road")
	map.selection.set_single("rc")
	check(not h.delete_hovered(Vector2(-50, -50)), "Delete with the cursor off the map is not for us")
	map.selection.set_single("ra")
	map.size = size_was
	map.queue_redraw()
	await process_frame


# --- the feed ----------------------------------------------------------------------------------

## A terrain-following road through a 3D-sculpted tunnel follows the bore floor (tools/re/sculpt3d_surface.py): every roads request carries the layer's
## 3D sculpt log as the editor holds it now (`sculpt3d`: a file in the live folder, written again only when the log changed; "" = no stroke).
func test_sculpt_log() -> void:
	print("RL-5: the 3D sculpt log goes with the roads request")
	await fresh()
	check(str(lr._request("ent_island", [], true).get("sculpt3d", "x")) == "", "no 3D sculpt: the request names no log")
	var st := Sculpt3dStore.new()
	st.layer = "ent_island"
	doc.sculpt3d["ent_island"] = st
	st.records = [{"n": 1, "tool": "tunnel", "r": 4.0, "dabs": [[0.0, 10.0, 0.0, 1.0, 0.0, 0.0]]},
		{"n": 2, "tool": "dig", "r": 3.0, "dabs": [[50.0, 12.0, 0.0, 0.0, 1.0, 0.0]]}]
	var p1 := str(lr._request("ent_island", [], true).get("sculpt3d", ""))
	check(p1 != "" and FileAccess.file_exists(p1), "the log is written for the worker (%s)" % p1)
	check(FileAccess.get_file_as_string(p1) == Sculpt3dStore.text_of(st.records), "the file holds the editor's records, one line each")
	check(str(lr._request("ent_island", [], false).get("sculpt3d", "")) == p1, "an unchanged log is not written again")
	st.records.append({"n": 3, "tool": "add", "r": 2.0, "dabs": [[80.0, 12.0, 0.0, 0.0, 1.0, 0.0]]})
	var p2 := str(lr._request("ent_island", [], true).get("sculpt3d", ""))
	check(p2 != p1 and FileAccess.file_exists(p2) and not FileAccess.file_exists(p1), "a new stroke: a new file, the old one goes")
	check(FileAccess.get_file_as_string(p2).count("\n") == 3, "with all three strokes")
	st.records.clear()
	check(str(lr._request("ent_island", [], true).get("sculpt3d", "x")) == "", "every stroke undone: no log")
	doc.sculpt3d.erase("ent_island")


func test_feed() -> void:
	print("RL-5: dragging a road point")
	await fresh()
	map.selection.set_single("ra")
	await step(10)
	var n0: int = wk.ops("roads").size()
	check(wk.ops("roads").size() == n0 and not wk.ops("roads").any(func(r: Dictionary) -> bool: return not r.has("warm")), "nothing sent before an edit")
	var press := sp(100, 0)
	mouse(press, true)
	move(sp(100, 10))
	move(sp(100, 20))  # (the first motion past DRAG_MIN_PX starts the drag: one interaction)
	check(doc.in_interaction() and lr.state() == "preview" and lr.chip_text() == "Live roads: road live (preview)", "dragging: the chip says road live (preview)")
	wk.hold = true
	await step(0)
	var pre := roads_reqs(true)
	check(pre.size() == 1 and lr.previews == 1, "the first state of the drag goes out at once as ONE preview (%d)" % pre.size())
	var req: Dictionary = pre[0]
	check(req["layer"] == "ent_island" and req["changed"] == ["ra"] and req["op"] == "roads" and str(req["out"]) == outd and str(req["build"]) != "",
		"it names the layer, the changed road, the out folder and the build")
	var ids: Array = (req["entities"] as Array).map(func(e: Dictionary) -> String: return str(e["id"]))
	check(ids == ["ra", "rb"] and (req["entities"][0]["props"]["points"] as Array).size() == 3, "ALL road lines of the layer, in document order: " + str(ids))
	check(req["entities"][0]["pos"] is Array and req["entities"][0]["parent"] == "ent_island" and req["entities"][0]["kind"] == "road",
		"entities.json form with plain JSON types (a Vector2 position is a list): " + str(req["entities"][0]["pos"]))
	check(absf(float(req["entities"][0]["props"]["points"][1][2]) - 20.0) < 1.5, "the entity is the dragged state (point 1 at z = 20)")
	move(sp(100, 30))
	await step(5)
	check(roads_reqs(true).size() == 1, "one preview at a time: the next waits for the worker's answer")
	wk.hold = false
	await step(0)
	check(stub.count("rl set ") == 1, "the preview's pieces went to the game as `rl set` (%d)" % stub.count("rl set "))
	check(not FileAccess.file_exists(outd.path_join("rlp1_%d_1.bin" % int(req["stroke"]))), "the piece file was consumed")
	check(roads_reqs(true).size() == 1, "inside PREVIEW_MS nothing more is sent (10 Hz at most)")
	move(sp(100, 40))
	await step(LiveRoads.PREVIEW_MS + 10)
	check(roads_reqs(true).size() == 2 and roads_reqs(false).is_empty(), "after PREVIEW_MS the newest state goes out as the next preview, no final yet")
	var before: int = stub.lines.size()
	mouse(sp(100, 40), false)  # the release
	check(not doc.in_interaction(), "released: the drag's interaction is closed")
	await step(0)
	check(await until(func() -> bool: return roads_reqs(false).size() == 1), "the release sends the FINAL request")
	var fin: Dictionary = roads_reqs(false)[0]
	check(fin["changed"] == ["ra"] and not bool(fin["preview"]) and absf(float(fin["entities"][0]["props"]["points"][1][2]) - 40.0) < 1.5, "with the released state")
	check(await until(func() -> bool: return lr.state() == "applied"), "the round ends: " + lr.chip_text())
	var ia := line_index("lt apply ", before)
	var is_ := line_index("rl set ", before)
	check(ia >= 0 and is_ > ia, "every `lt apply` of the payloads goes out BEFORE `rl set` (%d < %d)" % [ia, is_])
	check(lr.chip_text().begins_with("Live roads: road live, ground on 1 patch, "), "chip: " + lr.chip_text())
	check(lt.settle_pending, "the edit is live: its files wait for the settle (marked as for terrain)")
	check(roads_reqs(null).size() == 3 and lr.finals == 1, "one final, two previews")
	print("  the road check layer takes the worker's rows")
	check(not rc_layer.adopt([], ["ra"]), "no check answer yet: nothing to merge into (the layer's own check gives the first one)")
	rc_layer.model = RoadCheck.from_dict({"ok": false, "errors": 1, "issues": [{"severity": "error", "rule": "SLOPE", "kind": "road", "entity": "rb", "name": "B", "msg": "old", "nodes": [0]},
		{"severity": "error", "rule": "OLD", "kind": "road", "entity": "ra", "name": "A", "msg": "stale row of A", "nodes": [0]}]}, "x")
	req = wk.ops("roads")[wk.ops("roads").size() - 1]
	lr.issues_found.connect(func(rows: Array, seeds: Array) -> void: rc_layer.adopt(rows, seeds))  # (what GameOverlay does)
	lr._round = {"seeds": ["ra"]}
	lr._adopt_issues({"issues": [{"severity": "error", "rule": "FLAT", "kind": "road", "entity": "ra", "name": "A", "msg": "A is not flat there", "pos": [50.0, 0.0], "nodes": [1]}]})
	check(rc_layer.model.issues_of("ra").size() == 1 and rc_layer.model.issues_of("ra")[0]["rule"] == "FLAT" and rc_layer.model.issues_of("rb").size() == 1,
		"A's rows are replaced by the live ones, B's stay")
	check(rc_layer.model.key == rc_layer.current_sig() and not rc_layer.stale(), "the layer takes the answer as current: it does not ask again")
	lr._round = {}

	print("  the release where the drag began still sends a final request")
	var f0 := roads_reqs(false).size()
	map.selection.set_single("ra")
	await step(10)
	mouse(sp(100, 40), true)  # (the point is at z = 40 since the first drag)
	move(sp(100, 50))
	move(sp(100, 70))
	move(sp(100, 40))
	mouse(sp(100, 40), false)
	await step(0)
	check(await until(func() -> bool: return roads_reqs(false).size() == f0 + 1), "the final goes out (the worker sends the previewed pieces back)")
	await until(func() -> bool: return lr.state() == "applied")

	print("  undo / redo: a final request without a preview")
	doc.set_property("ra", "points", [[0.0, 10.0, 0.0], [100.0, 12.0, 15.0], [200.0, 14.0, 0.0]], false)
	await step(LiveRoads.COALESCE_MS + 10)
	await until(func() -> bool: return lr.state() == "applied")
	var p0 := roads_reqs(true).size()
	var f1 := roads_reqs(false).size()
	check(doc.undo(S), "undo")
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return roads_reqs(false).size() == f1 + 1) and roads_reqs(true).size() == p0, "undo -> one final, no preview")
	await until(func() -> bool: return lr.state() == "applied")
	doc.redo(S)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return roads_reqs(false).size() == f1 + 2), "redo -> one final")
	await until(func() -> bool: return lr.state() == "applied")

	print("  Shift+click inserts / extends: the partner roads' junction rows travel with the request")
	doc.set_property("rb", "junctions", [{"at": "start", "to": {"road": "A", "point": 2}}], false)
	await step(LiveRoads.COALESCE_MS + 10)
	await until(func() -> bool: return lr.state() == "applied")
	var f2 := roads_reqs(false).size()
	map.selection.set_single("ra")
	var pa: Array = pts_of("ra")
	var mid := sp((float(pa[0][0]) + float(pa[1][0])) * 0.5, (float(pa[0][2]) + float(pa[1][2])) * 0.5)
	var p1 := roads_reqs(true).size()
	mouse(mid, true, true)  # insert between 0 and 1: B's join on A's point 2 becomes 3
	mouse(mid, false, true)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return roads_reqs(false).size() == f2 + 1) and roads_reqs(true).size() == p1, "an insert sends one final (a one-shot interaction: no preview)")
	var ins: Dictionary = roads_reqs(false)[roads_reqs(false).size() - 1]
	var rows: Array = []
	for e: Dictionary in ins["entities"]:
		if e["id"] == "rb":
			rows = e["props"]["junctions"]
	check((ins["changed"] as Array).has("ra") and (ins["changed"] as Array).has("rb") and rows[0]["to"]["point"] == 3 and (ins["entities"][0]["props"]["points"] as Array).size() == 4,
		"it carries the new point and B's reindexed join (changed: %s)" % str(ins["changed"]))
	await until(func() -> bool: return lr.state() == "applied")
	var f3 := roads_reqs(false).size()
	mouse(sp(220, 0), true, true)  # extend after the end
	mouse(sp(220, 0), false, true)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return roads_reqs(false).size() == f3 + 1) and (roads_reqs(false)[f3]["entities"][0]["props"]["points"] as Array).size() == 5, "an end extension sends one final with five points")
	await until(func() -> bool: return lr.state() == "applied")
	var cache_n: int = lr._cache.size()
	check(cache_n == 2, "the entity JSON is cached per line (%d)" % cache_n)
	map.queue_redraw()


# --- states: not live, the game's gates, the settle ----------------------------------------------

func test_states() -> void:
	print("RL-5: not live, the game's gates, the settle")
	await fresh()
	map.selection.set_single("ra")
	await step(10)
	print("  the worker says the edit waits for the settle")
	worker_settle = "rails follow at the next start (a train route keeps its graph copy)"
	var s0: int = stub.count("rl set ")
	lt.settle_pending = false
	doc.set_property("ra", "points", [[0.0, 10.0, 0.0], [100.0, 12.0, 30.0], [200.0, 14.0, 0.0]], false)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return lr.state() == "settle"), "state: settle")
	check(lr.chip_text() == "Live roads: applies at the next settle (rails follow when the game restarts)" and lr.chip_tooltip().contains("rails follow") and lr.chip_tooltip().contains("Details: "),
		"the reason is in the chip text, in words; the original in the tooltip: " + lr.chip_text() + " | " + lr.chip_tooltip().get_slice("\n", 0))
	check(lt.settle_pending and stub.count("rl set ") == s0, "the auto-settle is marked as for terrain; nothing went to the game")
	worker_settle = null
	doc.set_property("ra", "points", [[0.0, 10.0, 0.0], [100.0, 12.0, 20.0], [200.0, 14.0, 0.0]], false)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return lr.state() == "applied"), "the next live edit clears it: " + lr.chip_text())

	print("  a worker failure")
	worker_fail = true
	doc.set_property("ra", "points", [[0.0, 10.0, 0.0], [100.0, 12.0, 25.0], [200.0, 14.0, 0.0]], false)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return lr.state() == "refused"), "state: refused (the worker): " + lr.chip_text())
	check(not lt.is_busy() and lr.state() == "refused", "the service is free again")
	worker_fail = false

	print("  nothing to send to the game (the worker had no piece to change)")
	worker_no_pieces = true
	var s1: int = stub.count("rl set ")
	doc.set_property("ra", "points", [[0.0, 10.0, 0.0], [100.0, 12.0, 26.0], [200.0, 14.0, 0.0]], false)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return lr.state() == "applied") and stub.count("rl set ") == s1, "ground only: no `rl set` line (%s)" % lr.chip_text())
	worker_no_pieces = false

	print("  the road is not loaded in the game")
	rl_set_reply = {"ok": true, "applied": [], "refused": [{"oid": "0123456789ab", "reason": "not_loaded"}], "ms": 0.1}
	doc.set_property("ra", "points", [[0.0, 10.0, 0.0], [100.0, 12.0, 27.0], [200.0, 14.0, 0.0]], false)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return lr.state() == "unloaded"), "state: unloaded: " + lr.chip_text())
	rl_set_reply = {"ok": true, "applied": [], "refused": [{"oid": "0123456789ab", "reason": "bad_points"}], "ms": 0.1}
	doc.set_property("ra", "points", [[0.0, 10.0, 0.0], [100.0, 12.0, 28.0], [200.0, 14.0, 0.0]], false)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return lr.state() == "refused") and lr.chip_text() == "Live roads: refused (points the game cannot use) · ▶ Play rebuilds it" and not lr.chip_text().contains("bad_points"), "any other refusal shows, in words: " + lr.chip_text())
	rl_set_reply = {}

	print("  the game switched live road writes off itself (its own kill switch): one quiet line, no button, nothing written to any ini")
	rl_set_reply = {"ok": false, "error": "live road writes are off: set [live_roads] set=1 in jc3mod.ini", "applied": [], "refused": [], "ms": 0}
	doc.set_property("ra", "points", [[0.0, 10.0, 0.0], [100.0, 12.0, 29.0], [200.0, 14.0, 0.0]], false)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return lr.dll == "gate"), "`rl set` refused by the game's own switch: live roads say so")
	check(lr.state() == "unavailable" and lr.unavailable_reason().contains("[live_roads]"), "state: unavailable (%s)" % lr.unavailable_reason())
	check(lr.chip_text() == "Live roads: not live (switched off in the game)", "the chip: " + lr.chip_text())
	check(lr.chip_tooltip().begins_with("Live roads are switched off in the game itself (its jc3mod.ini); your road edits reach the game with the next ▶ Play.") and not lr.chip_tooltip().contains("Enable")
		and lr.chip_tooltip().contains("Details: live road writes are off"), "one quiet line, the game's own text under Details: " + lr.chip_tooltip().replace("
", " / "))
	check(not lr.has_method("enable_in_game") and not lr.has_method("gate_off"), "there is no Enable step of live roads' own: the editor writes no ini for them")
	var n_before: int = roads_reqs(null).size()
	doc.set_property("ra", "points", [[0.0, 10.0, 0.0], [100.0, 12.0, 31.0], [200.0, 14.0, 0.0]], false)
	await step(LiveRoads.COALESCE_MS + 10)
	check(roads_reqs(null).size() == n_before, "no further requests while the game has it off (no endless retry)")
	rl_set_reply = {}
	lr.set_enabled(false)  # (Live roads off and on: a new session asks the game again, what a reconnect does too)
	lr.set_enabled(true)
	check(await until(func() -> bool: return lr.dll == "ok"), "a new session asks the game again (`rl status`): live again")
	await step(LiveRoads.COALESCE_MS + 10)
	await until(func() -> bool: return lr.state() == "applied" or lr.state() == "ready")

	print("  an old mod (no `rl` command)")
	rl_status_reply = {"ok": false, "error": "unknown command 'rl' (ping status tp ...)"}
	ctx.link.disconnect_link()
	await step(60)
	check(await until(func() -> bool: return lr.dll == "old"), "the probe says the game's mod is older than this editor")
	check(lr.state() == "unavailable" and lr.unavailable_reason() == GameLink.OLD_MOD and lr.chip_text() == "Live roads: not live (the game's mod is older than this editor)", "chip: " + lr.chip_text())
	check(lr.chip_tooltip().begins_with(GameLink.OLD_MOD + ".") and not lr.chip_tooltip().to_lower().contains("live roads") and not lr.chip_tooltip().to_lower().contains("install"), "the tooltip says the one message of the whole link, not a live-roads one: " + lr.chip_tooltip())
	rl_status_reply = {"ok": true}
	ctx.link.disconnect_link()
	await step(60)
	check(await until(func() -> bool: return lr.dll == "ok"), "a new game: probed again")

	print("  Live terrain off, Live roads off, no game")
	lt.set_enabled(false)
	check(lr.state() == "unavailable" and lr.unavailable_reason().contains("Live terrain is off"), "Live terrain off: " + lr.chip_text())
	var n1: int = roads_reqs(null).size()
	doc.set_property("ra", "points", [[0.0, 10.0, 0.0], [100.0, 12.0, 33.0], [200.0, 14.0, 0.0]], false)
	await step(LiveRoads.COALESCE_MS + 10)
	check(roads_reqs(null).size() == n1, "nothing is sent")
	lt.set_enabled(true)
	lr.set_enabled(false)
	check(lr.state() == "off" and lr.chip_text() == "Live roads: off", "switched off: " + lr.chip_text())
	doc.set_property("ra", "points", [[0.0, 10.0, 0.0], [100.0, 12.0, 34.0], [200.0, 14.0, 0.0]], false)
	await step(LiveRoads.COALESCE_MS + 10)
	check(roads_reqs(null).size() == n1, "switched off: nothing is sent")
	lr.set_enabled(true)
	check(await until(func() -> bool: return lr.dll == "ok"), "switched on: the game is probed again")
	await step(LiveRoads.COALESCE_MS + 10)
	await until(func() -> bool: return lr.state() == "applied" or lr.state() == "ready")

	print("  properties with no live part, a road added")
	lt.settle_pending = false
	var n2: int = roads_reqs(null).size()
	doc.set_property("ra", "speed_limit", 40.0, false)
	await step(LiveRoads.COALESCE_MS + 10)
	check(roads_reqs(null).size() == n2 and lt.settle_pending, "a speed limit sends nothing and only marks the settle")
	var nid := doc.add_entity("road", "ent_island", {"name": "N", "pos": Vector2(0, 0), "closed": false, "segments": 1, "points": [[0.0, 10.0, 200.0], [100.0, 10.0, 200.0]]})
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return roads_reqs(null).size() == n2 + 1) and (roads_reqs(null)[n2]["changed"] as Array).has(nid),
		"a road added goes to the worker (it answers that it waits for the settle)")
	await until(func() -> bool: return lr.state() != "working")

	print("  a settle runs while the road is edited")
	lt.begin_build()  # (the app: BuildPlay._build_job)
	lt.begin_settle()
	var n3: int = roads_reqs(null).size()
	doc.set_property("rb", "points", [[200.0, 14.0, 100.0], [200.0, 14.0, 330.0], [400.0, 14.0, 300.0]], false)
	await step(LiveRoads.COALESCE_MS + 10)
	check(roads_reqs(null).size() == n3 and lr.state() == "held" and lr.dirty.size() == 1, "while the settle builds nothing goes to the worker (the edit stays dirty), chip: " + lr.chip_text())
	lt.end_settle(true)
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return roads_reqs(null).size() == n3 + 1), "the road edited while the settle built is sent once after it (the worker binds the new build)")
	await until(func() -> bool: return lr.state() != "working")

	print("  the warm-up when a road is selected")
	lt.warm_enabled = true
	DirAccess.make_dir_recursive_absolute(lt.dropzone.path_join("terrain/jc3/patches"))
	for p: Array in [[8, 40], [9, 40]]:
		var pf := FileAccess.open(lt.patch_file(Vector2i(p[0], p[1])), FileAccess.WRITE)
		pf.store_string("x")
		pf.close()
	ctx.link.has_player = true
	ctx.link.player = Vector3(-12288 + 4 * 512, 0, 4096 + 3 * 512)  # far from the patches asked for: they come first all the same
	lr._warmed.clear()
	map.selection.set_single("rb")
	await step(10)
	map.selection.set_single("ra")
	await step(10)
	var warm_reqs: Array = wk.ops("roads").filter(func(q: Dictionary) -> bool: return q.has("warm"))
	check(warm_reqs.size() >= 1 and warm_reqs[warm_reqs.size() - 1]["changed"] == ["ra"], "selecting a road asks the worker to bind and name the patches along it")
	check(await until(func() -> bool: return wk.ops("warm").size() >= 1 and (wk.ops("warm")[0]["patches"] as Array) == [[8, 40]]), "LiveTerrain warms the first of them")
	var w_n: int = warm_reqs.size()
	map.selection.set_single("rb")
	map.selection.set_single("ra")
	await step(10)
	check(wk.ops("roads").filter(func(q: Dictionary) -> bool: return q.has("warm")).size() == w_n, "once per road and sync")
	lt.queue_free()
	lr.queue_free()
	ctx.link.queue_free()


# --- what lags behind a release (RL-5b): material, graph, the settle's plan --------------------------------

func move_a(z: float) -> void:
	doc.set_property("ra", "points", [[0.0, 10.0, 0.0], [100.0, 12.0, z], [200.0, 14.0, 0.0]], false)


## An edit and its whole final round (the chain ends when the state is "applied" again).
func edit_a(z: float) -> void:
	lr._known = RoadCheck.hashes(doc)  # (a new session in a test must not re-send the edits made so far)
	move_a(z)
	await step(LiveRoads.COALESCE_MS + 10)
	await until(func() -> bool: return lr.finals > 0 and not lr._final_busy and lr.state() != "waiting")


func ops_after(first: int) -> Array:
	return wk.reqs.slice(first).filter(func(q: Dictionary) -> bool: return not q.has("warm") and not bool(q.get("preview", false))).map(func(q: Dictionary) -> String: return str(q["op"]))


func test_lag() -> void:
	print("RL-5b: the road material, the road graph, the settle's plan")
	await fresh()
	check(await until(func() -> bool: return lr.graph_support == "ok"), "`rl graph` (no path) probed: the mod's usage line lists it: " + lr.graph_support)
	print("  no material pending, graph null: nothing of the lagging parts runs")
	var i0: int = wk.reqs.size()
	var v0: int = stub.count("world vegx 4")
	await edit_a(20.0)
	check(ops_after(i0) == ["roads"] and lr.state() == "applied", "a final alone: " + str(ops_after(i0)))
	await step(LiveTerrain.VEG_IDLE_MS + 50)
	check(stub.count("world vegx 4") == v0, "no material, so no `world vegx 4`")
	print("  the worker is NOT asked to decode the installed graph while idle (weak PCs: the first release that moves a graph node pays for it)")
	await step(10)
	await step(LiveTerrain.VEG_IDLE_MS)
	check(wk.ops("roads_graph").is_empty(), "no `roads_graph` request of any kind after a bind and an idle wait")

	print("  material_pending + graph reload: the order is ground, `rl set`, material, `lt apply`, `world vegx 4`, graph, `rl graph`")
	w_material = true
	w_graph = "reload"
	i0 = wk.reqs.size()
	var l0: int = stub.lines.size()
	v0 = stub.count("world vegx 4")
	await edit_a(30.0)
	check(ops_after(i0) == ["roads", "roads_material", "roads_graph"], "the worker's ops in order: " + str(ops_after(i0)))
	var il := line_index("lt apply ", l0)
	var ir := line_index("rl set ", l0)
	var im := line_index("lt apply ", ir)
	var ig := line_index("rl graph ", l0)
	check(il >= 0 and ir > il and im > ir and ig > im, "the game's lines in order: lt apply (ground) %d < rl set %d < lt apply (material) %d < rl graph %d" % [il, ir, im, ig])
	check(str(stub.lines[im]).contains("_rm.bin"), "the second `lt apply` carries the material payload: " + str(stub.lines[im]).right(40))
	check(chip_at.get("ground") == "Live roads: ground pending..." and chip_at.get("material") == "Live roads: material pending..." and chip_at.get("graph") == "Live roads: graph loading...",
		"the chip names the stage: " + str(chip_at))
	check(lr.state() == "applied" and lr.chip_text().begins_with("Live roads: road live, ground on 1 patch, material on 1, "), "chip at the end: " + lr.chip_text())
	check(lt.settle_pending and lr.graph_why == "" and lr.material_why == "", "settle pending, nothing waits for it that could be live")
	await step(LiveTerrain.VEG_IDLE_MS + 50)
	check(stub.count("world vegx 4") == v0 + 1, "`world vegx 4` once after the material, by LiveTerrain's idle rule")
	var sha: String = sha_of
	check(sha != "" and lr.graph_sha1 == sha and lr.plan_args() == ["--live", "global/roadgraph.roadgraphc=" + sha], "the acknowledged sha1 is handed to the plan: " + str(lr.plan_args()))
	var gpath: String = lr._graph_path
	check(FileAccess.file_exists(gpath), "the graph file stays while it is the one the game holds")
	await edit_a(35.0)
	check(not FileAccess.file_exists(gpath) and lr.graph_sha1 == sha_of and sha_of != sha, "the next graph replaces it: the older file goes, the sha1 follows")
	var mat_wk: Dictionary = wk.ops("roads_material")[0]
	check(str(mat_wk["out"]) == outd and str(mat_wk["build"]) != "" and int(mat_wk["stroke"]) > 0, "the material request names the out folder and the build")

	print("  a sync: the plan has run, nothing is held any more")
	var gp2: String = lr._graph_path
	lt.after_sync()
	check(lr.plan_args() == [] and not FileAccess.file_exists(gp2) and lr.graph_why == "", "after a sync no `--live` argument, the file is gone")
	await step(10)

	print("  graph = settle (lengths and samples only): no graph request, nothing on the chip (it is not a fault), the tooltip says it")
	w_graph = "settle"
	w_material = false
	i0 = wk.reqs.size()
	await edit_a(40.0)
	check(ops_after(i0) == ["roads"] and lr.graph_why == "" and lr.graph_lag and not lr.chip_text().contains("graph") and lr.chip_tooltip().contains("brought up to date by the next settle"),
		"chip: " + lr.chip_text())
	check(lr.plan_args() == [], "nothing live to tell the plan")

	print("  the worker has no graph to write (topology): graph at settle with its reason")
	w_graph = "reload"
	w_graph_settle = "the road network changed its topology"
	await edit_a(45.0)
	check(lr.graph_why == "the road network changed its topology" and lr.plan_args() == [], "graph_why: " + lr.graph_why)
	w_graph_settle = ""
	w_graph_fail = true
	await edit_a(46.0)
	check(lr.graph_why.begins_with("worker: ") and lr.state() == "applied" and not lr._final_busy, "a failing worker only delays the graph: " + lr.graph_why)
	w_graph_fail = false

	print("  the game refuses the graph, or loads other bytes")
	rl_graph_set = {"ok": false, "error": "the road graph is not valid", "ms": 1}
	await edit_a(47.0)
	check(lr.graph_why.begins_with("the game refused the graph: ") and lr.plan_args() == [] and lr.graph_support == "ok", "refused: " + lr.graph_why)
	rl_graph_set = {"ok": true, "sha1": "00".repeat(20)}
	await edit_a(48.0)
	check(lr.graph_why == "the game loaded other bytes than the worker wrote" and lr.plan_args() == [], "another sha1 is not kept: " + lr.graph_why)
	rl_graph_set = {}
	await edit_a(49.0)
	check(lr.graph_why == "" and lr.plan_args().size() == 2, "and a good answer after it is")

	print("  a road in a tunnel moves: only its floor changes, which the finished patches bring")
	w_graph = null
	w_material = true
	lt.settle_pending = false
	lt.bake = CountingBake.new()
	w_beds = true
	w_material_skipped = "unchanged"
	await edit_a(49.5)
	check((lt.bake as CountingBake).wants == 1, "they are asked for, once: %d" % (lt.bake as CountingBake).wants)
	check(lt.settle_pending, "the settle is pending for it")
	check(lt.chip_text() == "Live terrain: ground follows...", "the chip does not say no change, after the material round either: " + lt.chip_text())
	(lt.bake as CountingBake).wants = 0
	check(lt.chip_text() == "Live terrain: ground on", "they are there: " + lt.chip_text())
	w_beds = false
	lt.settle_pending = false
	w_material = false
	await edit_a(49.7)
	check((lt.bake as CountingBake).wants == 1 and lt.settle_pending, "a road that moves the island's ground: as before")
	lt.bake = null

	print("  the material cannot be made, is refused, or the worker breaks")
	w_material = true
	w_graph = null
	w_material_skipped = "the LOD 9 mesh of this build follows the corridors (finer quads under roads): the settle brings the road material"
	var rs0: int = wk.ops("resend").size()
	await edit_a(50.0)
	check(lr.material_why.begins_with("the LOD 9 mesh of this build") and lr.chip_text().ends_with(" · road material at the next settle") and lr.chip_tooltip().contains("Road material at the next settle"),
		"skipped by the worker: " + lr.chip_text())
	w_material_skipped = ""
	pend_material = true
	await edit_a(51.0)
	check(lr.material_why == "" and lr.material_wait == 1 and lr.chip_text().ends_with(" · road material waits for the area to load") and wk.ops("resend").size() == rs0,
		"a patch the game has not built keeps the material pending: accepted, said like the trees, never retried: " + lr.chip_text())
	check(lr.chip_tooltip().contains("Road material: 1 patch not built in the game yet; it keeps the edit and applies it by itself when the area loads") and lt.settle_pending, "the tooltip says it; the settle is pending for it")
	await step(15000)
	check(wk.ops("resend").size() == rs0, "and nothing is asked again however long it waits")
	pend_material = false
	print("  the ground of the edit itself: the game keeps it pending too (accepted, said, never retried)")
	lr.material_wait = 0  # (the material's own count lingers until the next material round or a sync, like `material_why`)
	w_material = false
	pend_ground = true
	lt.settle_pending = false
	await edit_a(51.5)
	check(lr.ground_wait == 1 and int(lr.last["patches"]) == 0 and lr.chip_text().begins_with("Live roads: road live, ") and lr.chip_text().ends_with(" · ground waits for the area to load") and lt.settle_pending,
		"the road is live, its ground waits for the area: " + lr.chip_text())
	check(lr.chip_tooltip().contains("Ground: the game has not built 1 patch under the road yet") and wk.ops("resend").size() == rs0, "the tooltip says it, and nothing was sent again")
	pend_ground = false
	w_material = true
	w_material_fail = true
	w_graph = "reload"
	i0 = wk.reqs.size()
	await edit_a(52.0)
	check(lr.material_why.begins_with("worker: ") and ops_after(i0).has("roads_graph") and lr.state() == "applied", "a broken material op does not stop the graph: " + lr.material_why)
	w_material_fail = false
	await edit_a(53.0)
	check(lr.material_why == "" and lr.chip_text().begins_with("Live roads: road live, ground on 1 patch, material on 1"), "the next one is whole: " + lr.chip_text())

	print("  the game's mod cannot load a graph")
	rl_graph_probe = {"ok": false, "error": "usage: rl probe OID | rl list [RADIUS] (m, default 500) | rl set PATH (an RLP1 file) | rl status [OID ...] | rl forget OID|all | rl persist list"}
	lr._known = RoadCheck.hashes(doc)
	lr._new_session()
	check(await until(func() -> bool: return lr.graph_support == "old"), "an old usage line: the mod has no `rl graph`")
	w_graph = "reload"
	i0 = wk.reqs.size()
	await edit_a(54.0)
	check(not ops_after(i0).has("roads_graph") and lr.graph_why == GameLink.OLD_MOD and lr.chip_text().ends_with(" · traffic graph at the next settle"), "no graph request (no wasted worker time): " + lr.chip_text())
	var gw0: int = wk.ops("roads_graph").size()
	await step(50)
	check(wk.ops("roads_graph").size() == gw0, "and no warm-up for a graph nobody can load")

	print("  the game switched road graph loads off itself: the graph waits for the settle, one quiet line, nothing to click")
	rl_graph_probe = {"ok": false, "error": "live road graph loads are off: set [live_roads] graph=1 in jc3mod.ini"}
	lr._known = RoadCheck.hashes(doc)
	lr._new_session()
	check(await until(func() -> bool: return lr.graph_support == "gate"), "the switch is found by the probe")
	await edit_a(55.0)
	check(lr.graph_why == LiveRoads.GRAPH_OFF and lr.chip_tooltip().contains("Traffic graph at the next settle: " + LiveRoads.GRAPH_OFF) and not lr.chip_tooltip().contains("Enable in game"), "the chip's tooltip says why, no button: " + lr.chip_tooltip().get_slice("\n", 2))
	check(lr.dll == "ok", "the road part is not the one that is off")
	rl_graph_probe = {"ok": false, "error": "usage: rl graph PATH (a roadgraphc file) | rl set PATH"}
	lr._known = RoadCheck.hashes(doc)
	lr._new_session()
	check(await until(func() -> bool: return lr.graph_support == "ok"), "a new session asks the game again: live graph again")
	lt.queue_free()
	lr.queue_free()
	ctx.link.queue_free()


# --- RL-5c: the live worker lets go of the ground files before a build ------------------------------------

## A BuildRunner job with a `before` step and a trivial python process.
func runner_job(before: Callable) -> Dictionary:
	return {"title": "job", "exe": Paths.python(), "args": ["-c", "print('ran')"], "before": before}


func test_release() -> void:
	print("RL-5c: the road worker lets go of the ground files before a build")
	await fresh()
	var got: Array = []
	var cb := func(ok: bool, why := "") -> void: got.append([ok, why])
	lr.release(cb)
	check(got == [[true, ""]] and wk.ops("roads_release").is_empty(), "nothing bound: nothing mapped, nothing asked, the build goes at once")
	got.clear()
	await edit_a(20.0)
	check(lr._bound, "a road request binds the worker (it maps the ground files from now on)")
	wk.hold = true
	lr.release(cb)
	await step(10)
	check(got.is_empty() and wk.ops("roads_release").size() == 1, "bound: `roads_release` goes to the worker and the build waits for its answer")
	wk.hold = false
	await step(10)
	check(got == [[true, ""]] and not lr._bound and lr._released, "answered: the build may start, the road layer counts as unbound and released (the worker touches no file until the rebind)")
	got.clear()
	lr.release(cb)
	check(got == [[true, ""]] and wk.ops("roads_release").size() == 1, "released already: no second request")
	await edit_a(25.0)
	check(lr._bound, "the next road op binds again by itself (nothing to send after the install)")
	print("  an old worker, a worker that fails, a worker that is gone")
	got.clear()
	w_release_reply = {"ok": false, "error": "unknown op 'roads_release'"}
	lr.release(cb)
	await step(10)
	check(got.size() == 1 and got[0][0] == false and str(got[0][1]).contains("older than this editor") and str(got[0][1]).contains("Restart the editor") and lr._bound,
		"an old worker: the build is refused with a clear text (a `reset` would drop the sculpt): " + str(got))
	got.clear()
	w_release_reply = {"ok": false, "error": "OSError: the file is busy"}
	lr.release(cb)
	await step(10)
	check(got.size() == 1 and got[0][0] == false and str(got[0][1]).contains("the file is busy"), "any other failure refuses it too, with the worker's words: " + str(got))
	got.clear()
	w_release_reply = {"ok": false, "error": "the worker stopped answering"}
	lr.release(cb)
	await step(10)
	check(got == [[true, ""]] and not lr._bound, "a worker process that is gone holds nothing: the build goes")
	w_release_reply = {}
	print("  a settle's build binds the road layer first, even with nothing bound (user report 2026-12-07)")
	got.clear()
	await fresh()
	check(not lr._bound and lr.prebind_layer() != "", "nothing bound, the project has a live road layer: " + lr.prebind_layer())
	lr.release(cb)
	check(got == [[true, ""]] and wk.ops("roads_release").is_empty(), "Play / Build (no settle): still nothing asked")
	got.clear()
	lt.settling = true
	lr.release(cb)
	await step(10)
	var rq: Array = wk.ops("roads_release")
	check(got == [[true, ""]] and rq.size() == 1 and rq[0].has("bind") and str(rq[0]["bind"]["layer"]) == lr.prebind_layer()
		and str(rq[0]["bind"]["build"]) == EditorContext.build_dir_of(ctx.doc.meta.get("project", {})),
		"a settle: `roads_release` names the build and layer to bind before the build removes its manifest: " + str(rq))
	lt.settling = false

	print("  the wire: a `reset` with tiles:true (every sync sends one) is not a tile list")
	var rw := LiveTerrainWorker.wire({"op": "reset", "tiles": true})
	check(rw.get("tiles") == true and rw.get("op") == "reset", "`reset` with tiles:true goes out as it is (wire() once iterated it: a script error, the reset never arrived): " + str(rw))
	var dw := LiveTerrainWorker.wire({"op": "delta", "tiles": [{"x": 1, "z": 2, "cur": PackedFloat32Array([1.0, 2.0]), "base": PackedFloat32Array([0.0, 1.0])}]})
	check((dw["tiles"] as Array).size() == 1 and (dw["tiles"][0] as Dictionary).has("b64") and (dw["tiles"][0] as Dictionary).has("base_b64"), "and a tile list is still encoded (cur and base as base64)")
	print("  BuildRunner: a job's `before` step")
	var runner := BuildRunner.new()
	root.add_child(runner)
	var order: Array = []
	runner.job_started.connect(func(j: Dictionary) -> void: order.append("started " + str(j.get("title", ""))))
	var pend: Array = []
	var slow := func(done: Callable) -> void:
		order.append("before")
		pend.append(done)
	var r0 := run_chain_start(runner, [runner_job(slow)])
	await process_frame
	await process_frame
	check(order == ["before"] and runner.running, "the process does not start while the step waits: " + str(order))
	(pend[0] as Callable).call(true, "")
	var res: Array = await until_chain(r0)
	check(res[1] == true and order == ["before", "started job"] and (res[0][0]["lines"] as PackedStringArray).has("ran"), "answered ok: the job runs (%s)" % str(order))
	order.clear()
	pend.clear()
	var r1 := run_chain_start(runner, [runner_job(slow), runner_job(Callable())])
	await process_frame
	await process_frame
	(pend[0] as Callable).call(false, "BUILD FAILED nothing: no way")
	res = await until_chain(r1)
	var j0: Dictionary = res[0][0] if not (res[0] as Array).is_empty() else {}
	check(res[1] == false and (res[0] as Array).size() == 1 and j0.get("before_error") == "BUILD FAILED nothing: no way" and int(j0.get("exit", 0)) == -2 and
		(j0["lines"] as PackedStringArray) == PackedStringArray(["BUILD FAILED nothing: no way"]), "answered not ok: the job fails without starting, the chain stops, the reason is its only line")
	var s := BuildRunner.summarize(j0["lines"], int(j0["exit"]), false, [])
	check(not s["ok"] and s["headline"] == "BUILD FAILED" and (s["details"] as Array).has("BUILD FAILED nothing: no way"), "and the build summary says so: " + str(s["headline"]))
	order.clear()
	pend.clear()
	var r2 := run_chain_start(runner, [runner_job(slow)])
	await process_frame
	await process_frame
	runner.cancel()
	(pend[0] as Callable).call(true, "")
	res = await until_chain(r2)
	check(res[1] == false and not runner.running and not order.has("started job"), "cancelled while the step waits: the chain ends, the job never starts")
	runner.queue_free()
	lt.queue_free()
	lr.queue_free()
	ctx.link.queue_free()


## Starts a chain and returns its result box (until_chain waits for it).
func run_chain_start(runner: BuildRunner, jobs: Array) -> Array:
	var box: Array = []
	var h := func(j: Array, ok: bool) -> void: box.append([j, ok])
	runner.chain_finished.connect(h, CONNECT_ONE_SHOT)
	runner.start(jobs)
	return box


func until_chain(box: Array) -> Array:
	var t0 := Time.get_ticks_msec()
	while box.is_empty() and Time.get_ticks_msec() - t0 < 20000:
		await process_frame
	return box[0] if not box.is_empty() else [[], false]


# --- RL-5 fixes (review + role-play round): a build holds every feed, the hold's end rebinds, a new drag pre-empts the lag, the pieces the game did not get ---------

func test_fixes() -> void:
	print("RL-5 fixes: a build holds every feed (review #1)")
	await fresh()
	var held := [false]
	lt.building = func() -> bool: return held[0]
	held[0] = true
	var n0: int = roads_reqs(null).size()
	lr._known = RoadCheck.hashes(doc)
	move_a(21.0)
	await step(LiveRoads.COALESCE_MS + 10)
	check(roads_reqs(null).size() == n0 and lr.dirty.size() == 1 and lr.state() == "held" and lr.chip_text() == "Live roads: waits for the build",
		"a build runs: the edit stays dirty and nothing goes to the worker: " + lr.chip_text())
	doc.begin_interaction("drag")
	move_a(25.0)
	await step(LiveRoads.PREVIEW_MS + 10)
	doc.end_interaction()
	await step(LiveRoads.COALESCE_MS + 10)
	check(roads_reqs(null).size() == n0 and lr.dirty.size() == 1, "a drag during the build: no preview, no final, still dirty")
	held[0] = false
	check(await until(func() -> bool: return roads_reqs(false).size() == 1 and lr.state() != "working"), "the build is over: ONE final goes out with the newest state")
	check(lr.dirty.is_empty() and absf(float(roads_reqs(false)[0]["entities"][0]["props"]["points"][1][2]) - 25.0) < 0.01, "carrying the state of the last edit")
	print("  warm-up: not during a build, not while the user drags, and the chip says what it does")
	lr._warmed.clear()
	var w0: int = wk.ops("roads").filter(func(q: Dictionary) -> bool: return q.has("warm")).size()
	held[0] = true
	map.selection.set_single("rb")
	await step(10)
	check(wk.ops("roads").filter(func(q: Dictionary) -> bool: return q.has("warm")).size() == w0, "no warm-up request while a build runs")
	held[0] = false
	doc.begin_interaction("another drag")
	await step(10)
	check(wk.ops("roads").filter(func(q: Dictionary) -> bool: return q.has("warm")).size() == w0, "none while the document is in an interaction")
	doc.end_interaction()
	wk.hold = true
	await step(10)
	check(wk.ops("roads").filter(func(q: Dictionary) -> bool: return q.has("warm")).size() == w0 + 1 and lr.state() == "preparing" and lr.chip_text() == "Live roads: preparing the ground...",
		"the warm-up runs once the user is idle, the chip says so: " + lr.chip_text())
	wk.hold = false
	await step(10)
	check(lr.state() != "preparing", "and says nothing once the worker has the road: " + lr.state())

	print("  the end of the hold: `roads_rebind` once, unless a sync already ended the worker's release")
	await edit_a(26.0)
	var rel: Array = []
	lr.release(func(ok: bool, why := "") -> void: rel.append(ok))
	await step(10)
	check(rel == [true] and lr._released and wk.ops("roads_rebind").is_empty(), "released for a build: no rebind yet")
	held[0] = true
	await step(10)
	check(wk.ops("roads_rebind").is_empty(), "while the build runs: none")
	held[0] = false
	await step(10)
	check(wk.ops("roads_rebind").size() == 1 and not lr._released, "the build is over (no sync): the worker is told to bind again")
	held[0] = true
	await step(10)
	held[0] = false
	await step(10)
	check(wk.ops("roads_rebind").size() == 1, "and not a second time")
	await edit_a(27.0)
	lr.release(func(ok: bool, why := "") -> void: pass)
	await step(10)
	lt.after_sync()  # a settle / Play: its `reset` ended the release
	held[0] = true
	await step(10)
	held[0] = false
	await step(10)
	check(wk.ops("roads_rebind").size() == 1 and not lr._released, "after a sync the reset did it: no rebind")

	print("  a final in flight when a build begins sends no further stage (and the next final names them again)")
	w_material = true
	w_graph = "reload"
	var i0: int = wk.reqs.size()
	lr._known = RoadCheck.hashes(doc)
	move_a(28.0)
	wk.hold = true  # the worker will not answer the final yet
	await step(LiveRoads.COALESCE_MS + 10)
	held[0] = true  # the worker still holds the final's reply; the build starts now
	wk.hold = false
	await until(func() -> bool: return not lr._final_busy)
	check(ops_after(i0) == ["roads"] and lr.state() != "working", "only the road op ran, no material, no graph: " + str(ops_after(i0)))
	held[0] = false
	await edit_a(29.0)
	check(ops_after(i0) == ["roads", "roads", "roads_material", "roads_graph"], "the next final runs the stages: " + str(ops_after(i0)))

	print("  a new drag pre-empts the stages that were not sent yet (8.5)")
	i0 = wk.reqs.size()
	var fin0 := lr.finals
	lr._known = RoadCheck.hashes(doc)
	move_a(30.0)
	wk.hold = true
	await step(LiveRoads.COALESCE_MS + 10)
	doc.begin_interaction("the next drag")  # the user grabs the point again while the worker computes the final
	wk.hold = false
	await until(func() -> bool: return not lr._final_busy)
	check(ops_after(i0) == ["roads"] and not lr._final_busy, "the chain ended before the material stage: " + str(ops_after(i0)))
	move_a(33.0)
	await step(LiveRoads.PREVIEW_MS + 10)
	doc.end_interaction()
	await until(func() -> bool: return lr.finals == fin0 + 2 and not lr._final_busy and lr.state() != "waiting")
	check(ops_after(i0).slice(0, 4) == ["roads", "roads", "roads_material", "roads_graph"], "the release's final then runs the lag stages: " + str(ops_after(i0)))
	var st: Dictionary = lr.last.get("stages", {})
	check(st.has("material") and st.has("graph") and st.has("chain") and lr.chip_tooltip().contains("Where the time went"), "the tooltip tells where the time of a round went: " + str(st))
	w_material = false
	w_graph = null

	print("  `ack`: the pieces the game did not take are told to the worker (review #3)")
	await fresh()
	var acks := func() -> Array: return wk.ops("ack")
	rl_set_reply = {"ok": false, "error": "timeout"}
	await edit_a(22.0)
	await step(LiveRoads.COALESCE_MS + 10)
	check(acks.call().size() >= 1 and (acks.call()[0]["oids"] as Array) == ["0123456789ab"] and acks.call()[0]["ok"] == false, "`rl set` timed out: the sent oids are acked as not held: " + str(acks.call().size()))
	for i in 5:
		await step(LiveRoads.COALESCE_MS + 10)
	check(lr.finals == 1 + LiveRoads.ACK_RETRIES and int(lr._retries.get("ra", 0)) == LiveRoads.ACK_RETRIES, "the road is sent again twice, no more: %d finals" % lr.finals)
	rl_set_reply = {}
	await edit_a(23.0)
	check(lr._retries.is_empty() and lr.state() == "applied", "an applied final clears the retry counter")
	var a_n: int = acks.call().size()
	rl_set_reply = {"ok": true, "stroke": 1, "applied": [], "refused": [{"oid": "0123456789ab", "reason": "fault:arrays.banking"}], "ms": 0.1}
	var f0 := lr.finals
	await edit_a(24.0)
	for i in 3:
		await step(LiveRoads.COALESCE_MS + 10)
	check(acks.call().size() == a_n + 1 and (acks.call()[a_n]["oids"] as Array) == ["0123456789ab"] and lr.finals == f0 + 1, "a refusal that will come again is acked, not sent again by itself")
	rl_set_reply = {"ok": true, "stroke": 1, "applied": [], "refused": [{"oid": "0123456789ab", "reason": "not_loaded"}], "ms": 0.1}
	a_n = acks.call().size()
	await edit_a(25.0)
	check(acks.call().size() == a_n, "`not_loaded` stays: the game keeps the piece and shows it when it loads")
	rl_set_reply = {}
	await edit_a(26.0)
	check(acks.call().size() == a_n, "an accepted file acks nothing")

	print("  LiveTerrain: a sculpt tile waits for the build too; a refused delta says the settle brings it")
	lt.building = func() -> bool: return held[0]
	lt.dirty = {"stub": {Vector2i(9, 41): true}}
	lt._due = 0
	held[0] = true
	lt.flush(now_ms)
	check(not lt.dirty.is_empty() and lt.state() == "held" and lt.chip_text() == "Live terrain: waits for the build", "a build runs: the tile stays dirty, chip: " + lt.chip_text())
	held[0] = false
	lt.flush(now_ms)
	check(lt.dirty.is_empty(), "the build is over: it goes out")
	lt.settle_pending = false
	lt._busy = true
	lt._agg = lt._new_agg(now_ms)
	lt._on_calc({"ok": false, "error": "a build is replacing the ground files", "settle": "a build is replacing the ground files", "released": true})
	check(lt.settle_pending and not lt._busy, "a worker that was released refuses the stroke: the settle brings it")
	lt.settle_pending = false
	lt._busy = true
	lt._agg = lt._new_agg(now_ms)
	lt._on_calc({"ok": true, "patches": [], "settle": "the build folder is not what the game holds"})
	check(lt.settle_pending and lt.note.contains("the exact ground of this stroke waits for the settle"), "a delta whose road binding failed: the settle, said in the note: " + lt.note)
	print("  review #4: after a sync the game's registry of kept pieces is emptied (once, and only when pieces went out)")
	var f_n: int = stub.count("rl forget")
	var pc_n: int = stub.count("lt persist clear")
	lt.after_sync()
	await step(10)
	check(stub.count("rl forget") == f_n + 1 and stub.lines.has("rl forget all"), "a sync after live pieces: `rl forget all`")
	check(stub.count("lt persist clear") == pc_n + 1, "... and `lt persist clear` (R2a-2: the road's ground went out as `lt apply`: the same sync, one place)")
	await step(10)
	lt.after_sync()
	await step(10)
	check(stub.count("rl forget") == f_n + 1 and stub.count("lt persist clear") == pc_n + 1, "a second sync with nothing sent in between: nothing")
	lt.queue_free()
	lr.queue_free()
	ctx.link.queue_free()


# --- words (review #8, P2a, P3a, N4) ---------------------------------------------------------------------

func test_words() -> void:
	print("RL-5 fixes: chip words, key hints")
	await fresh()
	var reasons := ["not_loaded", "not_road", "bad_points", "fault:arrays.banking", "fault:spline", "something odd went wrong", "0123456789ab broke", ""]
	for r: String in reasons:
		var w := LiveRoadsText.refusal(r)
		check(w != "" and not w.contains("fault:") and not w.contains("not_road") and not w.contains("not_loaded") and not w.contains("arrays.") and not w.contains("0123456789ab"),
			"refusal `%s` -> `%s`" % [r, w])
	check(LiveRoadsText.refusal("fault:arrays.banking") == "could not apply: banking" and LiveRoadsText.refusal("not_loaded") == "not loaded in the game yet", "the known ones read well")
	for jr: String in ["not_junction:CRoadObject", "bone_count:25!=19", "off", "not_ready", "palette_layout", "not_junction", "bone_count"]:  # (review2 #4: the DLL's strings carry a class / numbers after a colon)
		var jw := LiveRoadsText.refusal(jr)
		check(jw != "the game did not take it" and not jw.contains("_") and not jw.contains("!=") and not jw.contains("CRoadObject"), "junction refusal `%s` -> `%s`" % [jr, jw])
	var settles := {
		"road jc3mod_islet_road: closed changed": "Closed was switched on or off",
		"road X: preset changed (the corridor and the object's size: at the next settle)": "Road class was changed",
		"road A is under a group or turned: its live frame is not known here": "this road is moved as a whole (inside a group, or turned)",
		"a build is replacing the ground files: send it again after the build": "a build is running, the edit waits for it",
		"the game holds another build of hm_island than build/x (a Build without Play)": "the game runs another build than the project's folder",
		"the build has no saved terrain pass": "the road's asphalt follows with the settle",
		"rails follow at the next start (a train route keeps its graph copy)": "rails follow when the game restarts",
		"road X: piece 3 moves to another LOD 12 cell's location": "a piece of the road moved into another part of the world",
		"junk_name: 0x1f2e3d": "this kind of edit",
	}
	for k: String in settles:
		check(LiveRoadsText.settle(k) == settles[k], "settle `%s` -> `%s`" % [k.left(50), LiveRoadsText.settle(k)])
	check(LiveRoadsText.unavailable("live road writes are off: set [live_roads] set=1 in jc3mod.ini") == "switched off in the game" and LiveRoadsText.unavailable(GameLink.OLD_MOD) == GameLink.OLD_MOD_SHORT
		and LiveRoadsText.unavailable("Live terrain is off (x)") == "Live terrain is off (x)", "the game's own switch and the old mod in the editor's words, the rest as it is")
	print("  the chip says no engine words, whatever the worker or the game said")
	rl_set_reply = {"ok": true, "stroke": 1, "applied": [], "refused": [{"oid": "0123456789ab", "reason": "fault:arrays.banking"}, {"oid": "0123456789ab", "reason": "not_road"}], "ms": 0.1}
	await edit_a(31.0)
	var chip := lr.chip_text()
	check(chip == "Live roads: refused (could not apply: banking) (+1) · ▶ Play rebuilds it" and lr.chip_tooltip().contains("A road 0: could not apply: banking") and lr.chip_tooltip().contains("Details: fault:arrays.banking"),
		"refused: " + chip + " | " + lr.chip_tooltip().replace("\n", " / "))
	rl_set_reply = {}
	worker_settle = "road A: closed changed"
	await edit_a(32.0)
	check(lr.chip_text() == "Live roads: applies at the next settle (Closed was switched on or off)", "Closed: the reason is in the chip text: " + lr.chip_text())
	worker_settle = null
	print("  N4: a graph that only needs its lengths updated is not a fault on the chip")
	w_graph = "settle"
	await edit_a(33.0)
	check(not lr.chip_text().contains("graph") and lr.graph_why == "", "no \"graph at the settle\" after an ordinary edit: " + lr.chip_text())
	w_graph = null
	print("  P1: the live state is on the main screen while anything goes on")
	var ls := LiveStatus.new()
	root.add_child(ls)
	await step(LiveRoads.COALESCE_MS + 10)
	await until(func() -> bool: return lr.dirty.is_empty() and not lr._final_busy)
	lt.settle_pending = false
	lr.last = {}
	lr.settle_why = ""
	ls.setup(lr, lt)
	check(not ls.visible and ls.text == "", "idle: nothing on the status bar (%s)" % ls.text)
	var held_now := [false]
	lt.building = func() -> bool: return held_now[0]
	held_now[0] = true
	lr._known = RoadCheck.hashes(doc)
	move_a(34.0)
	await step(LiveRoads.COALESCE_MS + 10)
	check(ls.visible and ls.text == "Live roads: waits for the build" and ls.tooltip_text.contains("replacing the game's files"), "a build is in the way: " + ls.text)
	held_now[0] = false
	await until(func() -> bool: return lr.finals > 0 and not lr._final_busy and lr.state() != "waiting")
	check(ls.visible and ls.text == "Live edits are not in the game's files yet: they are saved when you pause", "the edit is live, its files wait for the settle: " + ls.text)
	lt.begin_build()  # (the app: BuildPlay._build_job)
	lt.begin_settle()
	check(ls.visible and ls.text == "Live terrain: settling (building the files)...", "the settle runs: " + ls.text)
	lt.end_settle(true)
	check(not ls.visible, "the settle is over: the line is gone (%s)" % ls.text)
	ls.queue_free()
	print("  P3a: the Select tool's hints name the point gestures of a selected line")
	var st := SelectTool.new()
	st.activate(map)
	map.selection.set_single("ra")
	var hint_texts: Array = st.key_hints({}).map(func(h: Array) -> String: return str(h[0]))
	check(hint_texts.has("Shift+click line / end / point") and hint_texts[hint_texts.size() - 1] == "Right drag", "a selected road: " + str(hint_texts))
	map.selection.set_single("")
	hint_texts = st.key_hints({}).map(func(h: Array) -> String: return str(h[0]))
	check(not hint_texts.has("Shift+click line / end / point"), "nothing selected: the usual hints")
	print("  P2a: the Closed row's tooltip says it is not live")
	Schemas.use_dir(Paths.workspace().path_join("tools/editor/schema"))  # (the real schema folder; the other parts of this suite use the stub's)
	check(str(Schemas.prop_def("road", "closed").get("tooltip", "")).contains("not live in a running game"), "the road schema's Closed tooltip")
	Schemas.use_builtin()
	lt.queue_free()
	lr.queue_free()
	ctx.link.queue_free()


# --- what the user can do after a refusal (role-play 14.6, finding 2) -------------------------------------

## Every reason the DLL gives, as it gives it (live_roads.cpp SetJob / SetJunctions; the whole-file errors of live_roads_math.h ParsePieces and live_terrain.cpp ReadPayloadFile; the editor's
## own `worker: ...`), with the words of the chip and the group of its step: later (the game applies it by itself) | half (it may show it half changed) | play (nothing changed in the
## game: the build brings the edit).
const DLL_REFUSALS := [
	["not_loaded", "not loaded in the game yet", "later"],
	["not_road", "the game has no road there", "play"],
	["bad_points", "points the game cannot use", "play"],
	["fault:arrays.banking", "could not apply: banking", "half"],
	["fault:spline", "could not apply: spline", "half"],
	["not_junction:CBuildingObject", "the game has no junction there", "play"],
	["bone_count:25!=19", "the junction model has another number of arms", "play"],
	["off", "junctions are switched off in the game", "play"],
	["not_ready", "the junction is not ready in the game yet", "later"],
	["palette_layout", "the game's junction has a layout this editor does not know", "play"],
	["fault:junction.palette", "could not apply: palette", "half"],
	["RLP1: piece 0 (oid 62d061d5059e): array banking has 8 values (0 or points - 2 = 5)", "the game could not read the edit", "play"],
	["RLP1 json_len 9000 past the end of the file", "the game could not read the edit", "play"],
	["not an RLP1 file (magic)", "the game could not read the edit", "play"],
	["RLP1: junction 0: bones missing", "the game could not read the edit", "play"],
	["cannot read the payload file build/x/rlp1_4_1.bin (also tried workspace\\build/x/rlp1_4_1.bin)", "the game could not read the edit", "play"],
	["worker: RuntimeError: the worker broke", "the editor's road worker failed", "play"],
]


func test_steps() -> void:
	print("Role-play 14.6 (finding 2): a refusal says what is in the game and what to do; `stale base` is sent again, not refused")
	await fresh()
	var raw_bits := ["RLP1", "62d061d5059e", "fault:", "!=", "_", "CBuildingObject", "banking has", "payload file", "oid"]
	for e: Array in DLL_REFUSALS:
		var r: String = e[0]
		var w := LiveRoadsText.refusal(r)
		var s := LiveRoadsText.step([r])
		var t := LiveRoadsText.tail([r])
		var clean := true
		for bit: String in raw_bits:
			clean = clean and not w.contains(bit) and not s.contains(bit) and not t.contains(bit)
		var shape := false
		match str(e[2]):
			"later":
				shape = s.contains("applies it by itself") and t == " · it follows when the game is ready"
			"half":
				shape = s.contains("half changed") and s.contains("▶ Play rebuilds it from the project") and s.contains("Details below") and t == " · ▶ Play rebuilds it"
			"play":
				shape = s.contains("keeps") and s.contains("as it was") and s.contains("saved in the project") and s.contains("▶ Play puts it in the game") and t == " · ▶ Play rebuilds it"
		check(LiveRoadsText.cure(r) == e[2] and w == e[1] and clean and shape, "`%s` -> words `%s`, step group %s, no raw text, the right step" % [r.left(40), w, e[2]])
	check(LiveRoadsText.step([]) == "" and LiveRoadsText.tail([]) == "", "nothing refused: no step")
	check(LiveRoadsText.step(["bone_count:25!=19"]).contains("the junction") and LiveRoadsText.step(["not_junction:CRoadObject", "palette_layout"]).contains("the junction")
		and LiveRoadsText.step(["bad_points"]).contains("the road") and LiveRoadsText.step(["bone_count:25!=19", "bad_points"]).contains("the road"), "a junction reason speaks of the junction, a mix of the road")
	check(LiveRoadsText.step(["not_loaded", "bad_points"]).contains("puts it in the game") and LiveRoadsText.step(["not_loaded", "fault:x"]).contains("half changed")
		and LiveRoadsText.step(["not_loaded", "not_ready"]).contains("by itself"), "a mix gets the step of its worst reason")
	check(LiveRoadsText.step(["not_road"], true).contains("The next settle or ▶ Play puts it in the game") and not LiveRoadsText.step(["not_road"]).contains("settle"),
		"the next settle is named only when one is pending")

	print("  the whole piece file refused (the final round's real string): the chip and the tooltip say what to do")
	var rlp1 := "RLP1: piece 0 (oid 62d061d5059e): array banking has 8 values (0 or points - 2 = 5)"
	rl_set_reply = {"ok": false, "error": rlp1, "applied": [], "refused": [], "ms": 0}
	await edit_a(61.0)
	check(lr.state() == "refused" and lr.chip_text() == "Live roads: refused (the game could not read the edit) · ▶ Play rebuilds it", "chip: " + lr.chip_text())
	var tip := lr.chip_tooltip()
	var sp := lt.settle_pending
	check(tip.contains("a road piece: the game could not read the edit") and tip.contains("The game keeps the road as it was; your edit is saved in the project.")
		and tip.contains("The next settle or ▶ Play puts it in the game." if sp else "▶ Play puts it in the game.") and tip.contains("Details: " + rlp1), "tooltip (settle pending %s): %s" % [sp, tip.replace("\n", " / ")])
	check(not lr.chip_text().contains("62d061d5059e") and not tip.split("Details:")[0].contains("62d061d5059e"), "no oid, no array words before the details")
	lt.settle_pending = false
	check(lr.chip_tooltip().contains("▶ Play puts it in the game.") and not lr.chip_tooltip().contains("The next settle"), "no settle pending: only Play is named")

	print("  a piece the game stopped in the middle of: it may be half changed")
	rl_set_reply = {"ok": true, "stroke": 1, "applied": [], "refused": [{"oid": "0123456789ab", "reason": "fault:arrays.banking"}], "ms": 0.1}
	await edit_a(62.0)
	check(lr.chip_text() == "Live roads: refused (could not apply: banking) · ▶ Play rebuilds it" and lr.chip_tooltip().contains("The game may show the road half changed.")
		and lr.chip_tooltip().contains("report it with the Details below") and lr.chip_tooltip().contains("Details: fault:arrays.banking"), "fault: " + lr.chip_text())

	print("  a junction the game keeps for later: nothing to do")
	rl_set_reply = {"ok": true, "stroke": 1, "applied": [], "refused": [{"oid": "ba9876543210", "kind": "junction", "reason": "not_ready"}], "ms": 0.1}
	await edit_a(63.0)
	check(lr.chip_text() == "Live roads: refused (the junction is not ready in the game yet) · it follows when the game is ready"
		and lr.chip_tooltip().contains("The game keeps the edit and applies it by itself once the junction is ready."), "not_ready: " + lr.chip_text())

	print("  the road is live, a junction of the same edit was refused: said on the applied chip")
	var road_row := {"oid": "0123456789ab", "n": 8, "regen": "near"}
	rl_set_reply = {"ok": true, "stroke": 1, "applied": [road_row], "refused": [{"oid": "ba9876543210", "kind": "junction", "reason": "bone_count:25!=19"}], "ms": 0.1}
	await edit_a(64.0)
	check(lr.state() == "applied" and lr.chip_text().contains("road live") and lr.chip_text().contains(" · 1 part of the edit not taken by the game (▶ Play rebuilds it)"), "partial: " + lr.chip_text())
	tip = lr.chip_tooltip()
	check(tip.contains("the junction model has another number of arms") and tip.contains("The game keeps the junction as it was; your edit is saved in the project.") and tip.contains("Details: bone_count:25!=19"),
		"the tooltip says which part and what to do: " + tip.replace("\n", " / "))
	rl_set_reply = {"ok": true, "stroke": 1, "applied": [road_row], "refused": [{"oid": "ba9876543210", "kind": "junction", "reason": "not_loaded"}], "ms": 0.1}
	await edit_a(65.0)
	check(lr.state() == "applied" and not lr.chip_text().contains("not taken") and not lr.chip_tooltip().contains("The game keeps the junction"), "a part the game keeps for its stream-in is not a refusal: " + lr.chip_text())

	print("  the editor's own road worker failed: nothing went to the game")
	rl_set_reply = {}
	worker_fail = true
	await edit_a(66.0)
	check(lr.chip_text() == "Live roads: refused (the editor's road worker failed) · ▶ Play rebuilds it", "worker: " + lr.chip_text())
	worker_fail = false

	print("  `stale base` (the DLL's own text): sent again, shown as being sent again; only a send that ran out is a refusal")
	await edit_a(67.0)
	check(lr.state() == "applied", "a good edit first: " + lr.chip_text())
	lt_stale = {"ground": 2, "material": 0}
	stale_seen = []
	var rs0: int = wk.ops("resend").size()
	await edit_a(68.0)
	check(stale_seen.size() == 2 and wk.ops("resend").size() - rs0 == 2 and not bool(stale_seen[0]["resending"]) and bool(stale_seen[1]["resending"]), "two stale answers, two `resend`s, the second send already says so")
	check(str(stale_seen[1]["roads"]) == "Live roads: ground pending (sent again: the game's ground changed)..." and str(stale_seen[1]["terrain"]) == "Live terrain: sending again (the game's ground changed)..."
		and not str(stale_seen[1]["roads"]).contains("refused") and not str(stale_seen[1]["terrain"]).contains("refused"), "the roads chip: %s | the terrain chip: %s" % [stale_seen[1]["roads"], stale_seen[1]["terrain"]])
	check(str(stale_seen[1]["tip"]).contains("re-streamed or changed since the editor read it") and str(stale_seen[1]["tip"]).contains("only a send that runs out is a refusal") and not str(stale_seen[1]["tip"]).contains("positions is"),
		"the tooltip says what the editor does: " + str(stale_seen[1]["tip"]).replace("\n", " / "))
	check(lr.state() == "applied" and lr.chip_text().begins_with("Live roads: road live, ground on 1 patch") and lr.ground_why == "" and not lt.resending() and not lr.chip_text().contains("refused"),
		"taken at the third send: no refusal was shown: " + lr.chip_text())
	lt_stale = {"ground": 3, "material": 0}
	stale_seen = []
	await edit_a(69.0)
	check(stale_seen.size() == 3 and not lt.resending(), "three stale answers in a row: the sends ran out")
	check(lr.state() == "applied" and lr.ground_why.begins_with("stale base: positions is 3505ddb0") and lr.chip_text().contains("road live") and lr.chip_text().ends_with(" · ground at the next settle")
		and not lr.chip_text().contains("ground on"), "the road is live, its ground follows the settle: " + lr.chip_text())
	tip = lr.chip_tooltip()
	check(tip.contains("Ground at the next settle: the game's ground kept changing while it was sent (the settle brings the edit).") and tip.contains("Details: stale base: positions is 3505ddb0"),
		"the tooltip says it, the game's text is in the details: " + tip.replace("\n", " / "))
	check(lt.state() == "refused" and lt.chip_text() == "Live terrain: refused the game's ground kept changing", "the terrain chip counts it as a refusal now: " + lt.chip_text())
	await edit_a(70.0)
	check(lr.ground_why == "" and lr.chip_text().begins_with("Live roads: road live, ground on 1 patch"), "the next edit is whole again: " + lr.chip_text())
	check(LiveRoadsText.settle("the game refused it (%s)" % STALE_BASE) == "the game's ground kept changing while it was sent" and LiveRoadsText.ground(STALE_BASE).begins_with("the game's ground kept changing")
		and LiveRoadsText.ground("outside the 8x8 CPU window") == "outside the 8x8 CPU window", "the road material's reason and the ground words: other texts stay as the game said them")
	rl_set_reply = {}


# --- the settle that failed, the settle that must fail (role-play 1b) -------------------------------------

# --- the game's own switches: `gates` of its status / pose events (rl-trees' report 9.2) -----------------------------------------------

const GATE_KEYS := ["live_terrain.enabled", "live_terrain.apply", "live_roads.enabled", "live_roads.set", "live_roads.graph", "live_roads.junctions", "live_veg.enabled", "live_veg.apply",
	"live_locations.enabled", "live_locations.add", "settle_live.enabled", "house_live.enabled", "level_design.enabled"]


## What the game's pose event carries: every gate's effective value, `off` of them false.
func gates_with(off: Array) -> Dictionary:
	var g := {}
	for k: String in GATE_KEYS:
		g[k] = not off.has(k)
	return g


func pose_gates(g: Dictionary) -> void:
	ctx.link._on_event({"ev": "pose", "gates": g})


func test_gates() -> void:
	print("the game's own switches (status.gates): not live at once, no refusal needed; asked again when they are back")
	await fresh()
	veg_probe = {"ok": true, "kept": 0, "reapplied": 0, "dropped": 0, "blocks": []}
	lr._known = RoadCheck.hashes(doc)
	lr._new_session()
	check(await until(func() -> bool: return lr.dll == "ok" and lr.graph_support == "ok" and lr.veg.support == "ok"), "a game that reports no gates (an older mod) is judged by its answers: ok")
	check(ctx.link.gates.is_empty() and not ctx.link.gate_off("live_roads.set") and ctx.link.first_off(GATE_KEYS) == "", "no report, no switch off: the editor repeats no default")
	var seen := [0]
	ctx.link.gates_changed.connect(func() -> void: seen[0] += 1)
	pose_gates(gates_with([]))
	check(seen[0] == 1 and lr.dll == "ok" and lr.state() != "unavailable", "all on: one change signal, nothing is switched off")
	pose_gates(gates_with([]))
	check(seen[0] == 1, "the same switches again: no change signal")
	pose_gates(gates_with(["live_locations.add", "settle_live.enabled"]))
	check(seen[0] == 2 and lr.dll == "ok" and lr.graph_support == "ok" and lr.veg.support == "ok", "switches that are not the roads' change nothing for them")
	print("  live_roads.set off: not live at once (no edit refused first), nothing is sent, and when it is back the edit made meanwhile goes out")
	var sets0: int = stub.count("rl set ")
	pose_gates(gates_with(["live_roads.set"]))
	check(lr.dll == "gate" and lr.state() == "unavailable" and lr.chip_text() == "Live roads: not live (switched off in the game)", "the chip says it: " + lr.chip_text())
	check(lr.chip_tooltip().begins_with("Live roads are switched off in the game itself") and lr.chip_tooltip().contains("Details: [live_roads] set=0 in jc3mod.ini (a kill switch)"), "the one quiet line, the game's switch under Details: " + lr.chip_tooltip().replace("
", " / "))
	var f0: int = lr.finals
	move_a(61.0)
	await step(LiveRoads.COALESCE_MS + 10)
	check(lr.finals == f0 and stub.count("rl set ") == sets0, "nothing goes to the game (the edit is in the project: the new session finds it by what changed)")
	pose_gates(gates_with([]))
	check(await until(func() -> bool: return lr.dll == "ok"), "the switch is back: the game is asked again")
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return lr.finals > f0 and not lr._final_busy and lr.state() != "waiting") and stub.count("rl set ") == sets0 + 1, "and the edit made meanwhile is sent, with no new edit: " + lr.chip_text())
	print("  live_terrain.apply off: the ground under the road goes through it, so live roads are not live either; back on = the edit made meanwhile goes out")
	f0 = lr.finals
	pose_gates(gates_with(["live_terrain.apply"]))
	check(lr.state() == "unavailable" and lr.chip_text() == "Live roads: not live (Live terrain is switched off in the game)" and lt.switched_off(), "the chip says why: " + lr.chip_text())
	var sets_t: int = stub.count("rl set ")
	lr._known = RoadCheck.hashes(doc)
	move_a(61.5)
	await step(LiveRoads.COALESCE_MS + 10)
	check(lr.finals == f0 and stub.count("rl set ") == sets_t, "nothing is sent while the ground cannot follow")
	pose_gates(gates_with([]))
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return lr.finals > f0 and not lr._final_busy and lr.state() != "waiting") and stub.count("rl set ") == sets_t + 1, "back on: the edit made meanwhile goes out by itself: " + lr.chip_text())
	print("  live_roads.enabled off before the first probe: the game is not asked")
	pose_gates(gates_with(["live_roads.enabled"]))
	var st0: int = stub.count("rl status")
	lr._new_session()
	check(lr.dll == "gate" and stub.count("rl status") == st0, "a game that reports its roads off gets no `rl status`")
	pose_gates(gates_with([]))
	check(await until(func() -> bool: return lr.dll == "ok" and lr.graph_support == "ok" and lr.veg.support == "ok"), "back on: asked again, everything is known again")
	print("  live_roads.graph off: the graph waits for the settle, said without asking the game; on again: the graph is live again")
	pose_gates(gates_with(["live_roads.graph"]))
	check(lr.graph_support == "gate", "the graph's switch is off")
	w_graph = "reload"
	var i0: int = wk.reqs.size()
	await edit_a(62.0)
	check(not ops_after(i0).has("roads_graph") and lr.graph_why == LiveRoads.GRAPH_OFF and lr.chip_text().ends_with(" · traffic graph at the next settle"), "no graph request, the chip says it waits: " + lr.chip_text())
	pose_gates(gates_with([]))
	check(lr.graph_support == "ok", "on again")
	i0 = wk.reqs.size()
	await edit_a(63.0)
	check(ops_after(i0).has("roads_graph"), "and the next edit loads the graph")
	w_graph = null
	print("  live_veg off: the trees wait for the settle; on again: the trees are live again")
	pose_gates(gates_with(["live_veg.apply"]))
	check(lr.veg.support == "gate" and lr.veg.why == "[live_veg] apply=0 in jc3mod.ini (a kill switch)", "the trees' switch is off: " + lr.veg.why)
	await edit_a(64.0)
	check(lr.chip_text().ends_with(" · rest of the trees at the next settle") and lr.chip_tooltip().contains("live trees are switched off in the game"), "the chip says the rest waits: " + lr.chip_text())
	lt.after_sync()  # (a sync forgets the trees' words, not the game's switch)
	await step(30)
	check(lr.veg.support == "gate" and lr.veg.why != "", "a sync does not forget it: " + lr.veg.why)
	pose_gates(gates_with([]))
	check(lr.veg.support == "ok" and lr.veg.why == "", "on again")
	print("  live_roads.junctions off: junction models wait for the settle")
	pose_gates(gates_with(["live_roads.junctions"]))
	check(lr.junction_gate, "junction models: the game has them off")
	pose_gates(gates_with([]))
	check(not lr.junction_gate, "and on again")
	ctx.link.disconnect_link()
	check(ctx.link.gates.is_empty(), "a closed link forgets what the game said")
	lt.queue_free()
	lr.queue_free()
	ctx.link.queue_free()


# --- the live chain in the editor's session log (F5) ---------------------------------------------------------------------------

func test_session_trace() -> void:
	print("the live chain in the session log: what the editor sent, what the game answered, the chip text, the recoveries")
	await fresh()
	var p := SessionLog.open_at(_tmp().path_join("slog"))
	SessionLog.watch_live("roads", lr)
	SessionLog.watch_live("terrain", lt)
	await edit_a(71.0)
	var t := FileAccess.get_file_as_string(p)
	check(t.contains("[roads] final #1: ra") and t.contains("[terrain] round: worker op 'roads'") and t.contains("[roads] worker answered the final: ok true, pieces true, payloads 1") and t.contains("[roads] rl set #1: 1 piece(s) for ra")
		and t.contains("[roads] rl set answered: ok true, applied 1, refused []") and t.contains("[terrain] round over: applied, 1 patch(es) applied") and t.contains("[roads] chain over"), "one edit: final, round, worker, rl set and its answer, chain over")
	check(t.contains("[chip] roads: Live roads: ground pending") and t.contains("[chip] roads: Live roads: road live, ground on 1 patch"), "and the chip texts the user saw, in the timeline")
	check(t.find("[roads] final #1") < t.find("[roads] rl set #1") and t.find("[roads] rl set #1") < t.find("[roads] rl set answered") and t.find("[roads] rl set answered") < t.find("[roads] chain over"), "in the order the chain ran")
	move_a(72.0)
	await step(LiveRoads.COALESCE_MS + 10)
	check(t.count("preview #") == 0, "a typed edit gives no preview line")
	rl_set_reply = {"ok": true, "stroke": 1, "applied": [], "refused": [{"oid": "0123456789ab", "reason": "bad_points"}], "ms": 0.1}
	await edit_a(73.0)
	rl_set_reply = {}
	lt_stale["ground"] = 1
	await edit_a(74.0)
	pose_gates(gates_with(["live_roads.graph"]))
	ctx.link.disconnect_link()
	t = FileAccess.get_file_as_string(p)
	check(t.contains("rl set answered: ok true, applied 0, refused [\"bad_points\"]"), "a refusal names its reason")
	check(t.contains("[terrain] patch 8,40: the game's patch changed under the edit (stale base), send #1 of 3"), "a stale base names its patch and the send")
	check(t.contains("[gates] the game's switches off: [\"live_roads.graph\"]"), "the game's switches off are written when they change")
	SessionLog.close()
	lt.queue_free()
	lr.queue_free()
	ctx.link.queue_free()


func test_settle_stops() -> void:
	print("RL-5 settle fix: a failed settle stays failed until the document changes (no retry loop)")
	await fresh()
	var due := [0]
	lt.settle_due.connect(func() -> void: due[0] += 1)
	lt.settle_pending = true  # (a road edit marked it)
	lt._last_edit = now_ms
	await step(LiveTerrain.SETTLE_IDLE_MS + 10)
	check(due[0] == 1, "a settle pending and quiet: asked once")
	await step(LiveTerrain.SETTLE_IDLE_MS + 10)
	check(due[0] == 2, "nobody started it (Play busy ...): asked again after the next quiet window, as before")
	lt.begin_build()  # (the app: BuildPlay._build_job)
	lt.begin_settle()
	lt.end_settle(false)
	check(lt.settle_failed and lt.settle_pending and lt.settle_blocked(), "the build failed: stopped, and the edits are still pending")
	check(lt.settle_status() == "Settle stopped: the build failed; ▶ Play shows what it refused. Your next edit tries again.", "words: " + lt.settle_status())
	for i in 4:
		await step(LiveTerrain.SETTLE_IDLE_MS + 10)
	check(due[0] == 2, "four quiet windows later: not asked again (it was every ~4 s, building the same failing project each time)")
	var ls := LiveStatus.new()
	root.add_child(ls)
	ls.setup(lr, lt)
	check(ls.visible and ls.text == lt.settle_status() and ls.tooltip_text == lt.settle_hint(), "the status bar says it: " + ls.text)
	check(lt.chip_tooltip().contains("Settle stopped") and lr.chip_tooltip().contains("Settle stopped"), "and so do both chips' tooltips")
	doc.set_property("ent_tower", "name", "Tower 2", false)  # the document changes (a building: not something the live roads care about): that may be the fix
	await step(10)
	check(not lt.settle_failed and lt.settle_status() == "" and ls.text == "Live edits are not in the game's files yet: they are saved when you pause",
		"an edit re-arms it: the stopped words give way to the ordinary pending line (%s)" % ls.text)
	check(due[0] == 2, "... and it waits for the quiet window after that edit")
	await step(LiveTerrain.SETTLE_IDLE_MS + 10)
	check(due[0] == 3, "asked again once the edit is quiet")
	lt.begin_build()  # (the app: BuildPlay._build_job)
	lt.begin_settle()
	lt.end_settle(false, "you cancelled it")
	check(lt.settle_status() == "Settle stopped: you cancelled it. Your next edit tries again.", "a cancel says so: " + lt.settle_status())
	lt.mark_settle()  # (a live edit with no live part: a sculpt stroke, a paint dab or a setting reaches the settle this way)
	check(not lt.settle_failed, "a live edit re-arms it as well")
	lt.begin_build()  # (the app: BuildPlay._build_job)
	lt.begin_settle()
	lt.end_settle(false)
	var n_now: int = due[0]
	lt.after_sync()  # a Play went through: the files hold the edits
	check(not lt.settle_failed and not lt.settle_pending and lt.settle_status() == "", "a successful sync clears the stopped state")
	lt.begin_build()  # (the app: BuildPlay._build_job)
	lt.begin_settle()
	lt.end_settle(false)
	lt.end_settle(true)
	check(not lt.settle_failed, "a settle that succeeds is not failed")
	check(due[0] == n_now, "(nothing asked in between)")
	ls.queue_free()

	print("  undo and redo are document changes too (round 1b: nothing started after an undo that followed a failed settle)")
	lt.after_sync()
	lr._known = RoadCheck.hashes(doc)
	move_a(36.0)  # the bend that the build refuses
	await step(LiveRoads.COALESCE_MS + 10)
	await until(func() -> bool: return lr.finals > 0 and not lr._final_busy and lr.state() != "waiting")
	lt.settle_pending = true
	lt._last_edit = now_ms
	lt.begin_build()  # (the app: BuildPlay._build_job)
	lt.begin_settle()
	lt.end_settle(false)
	var scope_a := doc.scope_of("ra")
	var d_u: int = due[0]
	for i in 3:
		await step(LiveTerrain.SETTLE_IDLE_MS + 10)
	check(lt.settle_failed and due[0] == d_u, "the settle with the bend failed and stays failed")
	check(doc.undo(scope_a), "the bend is undone")
	await step(10)
	check(not lt.settle_failed, "an undo re-arms the settle")
	for i in 3:
		await step(LiveTerrain.SETTLE_IDLE_MS + 10)
	check(due[0] > d_u and lt.settle_pending, "and the settle is asked for again within the quiet windows that follow (%d asks)" % (due[0] - d_u))
	lt.begin_build()  # (the app: BuildPlay._build_job)
	lt.begin_settle()
	lt.end_settle(false)
	d_u = due[0]
	for i in 3:
		await step(LiveTerrain.SETTLE_IDLE_MS + 10)
	check(lt.settle_failed and due[0] == d_u, "it fails again and stays failed")
	check(doc.redo(scope_a), "the bend is redone")
	await step(10)
	check(not lt.settle_failed, "a redo re-arms it as well")
	for i in 3:
		await step(LiveTerrain.SETTLE_IDLE_MS + 10)
	check(due[0] > d_u, "and the settle is asked for again (%d asks)" % (due[0] - d_u))

	print("  a road problem the build would refuse: the settle waits instead of building what must fail, then starts by itself")
	lt.after_sync()
	var v := Validator.new()
	v.bind(doc)
	var flat := {"rule": "road.flat", "severity": "error", "text": "not flat across 36 m", "entity": "ra", "pos": null, "field": "points", "fixes": []}
	v.publish("roads", [flat])
	check(SettleController.road_wait(v) == SettleController.ROADS_FIRST, "an error row of the road check holds the settle")
	v.set_stale("roads", true)
	check(SettleController.road_wait(v) == "", "a stale row (being rechecked) neither blocks nor is believed")
	v.publish("roads", [flat.merged({"severity": "warning"}, true)])
	check(SettleController.road_wait(v) == "", "a warning never blocks")
	v.publish("roads", [])
	v.publish("builder", [flat])
	check(SettleController.road_wait(v) == "", "only the road check's rows hold it (the builder pre-check is Play's business)")
	check(SettleController.road_wait(null) == "", "no validator: nothing in the way")
	v.publish("builder", [])
	v.publish("roads", [flat])
	lt.settle_pending = true
	lt._last_edit = now_ms
	lt.set_settle_wait(SettleController.road_wait(v))
	var d0: int = due[0]
	await step(LiveTerrain.SETTLE_IDLE_MS * 2 + 10)
	check(due[0] == d0, "while the road problem stands the settle is not asked for, however long it is quiet")
	check(lt.settle_status() == "Settle waits: fix the road problems first (Problems)", "words: " + lt.settle_status())
	check(lt.settle_hint().contains("▶ Play builds anyway"), "the tooltip says Play still builds and shows it: " + lt.settle_hint())
	lt.auto_settle = false
	check(lt.settle_status() == "", "no words while Auto-settle is off (nothing would start anyway)")
	lt.auto_settle = true
	v.publish("roads", [])
	lt.set_settle_wait(SettleController.road_wait(v))
	await step(10)
	check(due[0] == d0 and lt.settle_status() == "", "the problem is gone: the settle does not start at once (R2a U1: the end of the hold starts the quiet window)")
	await step(LiveTerrain.SETTLE_IDLE_MS + 10)
	check(due[0] == d0 + 1, "it starts by itself after that quiet window, no new edit needed")

	print("  R2a U1: the Ctrl+Z that lifts the road hold: its live final goes out first, the settle follows after the quiet window")
	lt.after_sync()
	lr._known = RoadCheck.hashes(doc)
	v.publish("roads", [])
	lt.set_settle_wait(SettleController.road_wait(v))
	move_a(36.0)  # the bend
	await step(LiveRoads.COALESCE_MS + 10)
	check(await until(func() -> bool: return lr.finals > 0 and not lr._final_busy and lr.state() != "waiting"), "the bend went out live")
	v.publish("roads", [flat])  # the road check says FLAT: the hold
	lt.set_settle_wait(SettleController.road_wait(v))
	await step(LiveTerrain.SETTLE_IDLE_MS * 2)
	var d1: int = due[0]
	var r1: int = roads_reqs(null).size()
	check(doc.undo(doc.scope_of("ra")), "Ctrl+Z")
	v.publish("roads", [])  # (the recheck is quicker than the final: the hold is lifted while the undo's edit has not gone out yet)
	lt.set_settle_wait(SettleController.road_wait(v))
	check(lr._feed_busy() and lt.settle_wait == "" and lt.settle_pending, "the hold is lifted, the undo's final has not gone out yet")
	await step(LiveTerrain.SETTLE_IDLE_MS + 10)
	check(roads_reqs(null).size() == r1 + 1, "the undo's final went out ...")
	check(due[0] == d1, "... and the settle was not asked for in the same quiet window (it used to start at once and hold the final for the whole build)")
	await step(LiveTerrain.SETTLE_IDLE_MS + 10)
	check(due[0] == d1 + 1, "it is asked for after the quiet window that followed the final")
	v = null

	print("  round 1b R3 / R5: an edit held during a settle keeps a settle pending; a not-live edit says so at once")
	await fresh()
	lt.after_sync()
	lr._known = RoadCheck.hashes(doc)
	lt.begin_build()  # (the app: BuildPlay._build_job)
	lt.begin_settle()  # the settle builds ...
	move_a(23.0)  # ... and an edit is made meanwhile: held
	await step(LiveRoads.COALESCE_MS + 10)
	check(lr.state() == "held" and not lr.dirty.is_empty(), "the edit waits for the build: " + lr.state())
	lt.end_settle(true)  # the build is over: its files do not hold that edit
	check(lt.settle_pending and not lr.dirty.is_empty(), "the settle that ended is not the last one: a settle is pending again while the edit waits")
	await step(LiveRoads.COALESCE_MS + 10)  # (the fake clock: the final is due now)
	check(await until(func() -> bool: return lr.finals > 0 and not lr._final_busy and lr.state() != "waiting"), "the held edit goes out as a final once the build is over")
	check(lt.settle_pending, "and a settle stays pending after the edit went live")
	lt.after_sync()
	lt.settle_pending = false
	doc.set_property("ra", "speed_limit", 30, false)
	check(lr.state() == "settle" and lr.chip_text().begins_with("Live roads: applies at the next settle (") and lt.settle_pending, "a not-live edit: the chip says so at once, before any round: " + lr.chip_text())
	var lsx := LiveStatus.new()
	root.add_child(lsx)
	lsx.setup(lr, lt)
	check(lsx.visible and lsx.text == lr.chip_text(), "and so does the status bar: " + lsx.text)
	lsx.queue_free()


# --- the Live ▾ popover, the actions, Problems ------------------------------------------------

func test_ui() -> void:
	print("RL-5: the Live roads switch, its state line, Problems")
	for n: Node in [lr, lt, ctx.link if ctx != null else null]:
		if n != null and is_instance_valid(n):
			n.queue_free()
	if map != null:
		map.queue_free()
	lr = null
	lt = null
	await process_frame
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	shell.layout_path = _tmp().path_join("layout_rl5.cfg")  # (a test never writes the user's layout)
	var acts: Actions = main.ctx.actions
	var ov: GameOverlay = main.map.game_overlay
	var gc: GameControls = main.game_controls
	ov.link.set_enabled(false)
	await process_frame
	check(ov.roads != null and ov.terrain != null and ov.roads.lt == ov.terrain, "the overlay owns Live roads next to Live terrain, on the same service")
	check(acts.has_handler("game.live_roads") and not acts.has_handler("game.live_roads_enable") and shell.menus.item_action("Game", "Live roads") == "game.live_roads",
		"the switch exists and the Game menu lists it; there is no Enable action of live roads' own (they are part of the live link, like Live terrain)")
	ov.link.state = GameLink.CONNECTED
	ov.link.last_pose_ms = ov.link.now_ms()
	ov.link.link_state.emit("connected")
	shell.refresh_surfaces()
	await process_frame
	check(gc.live_pop.control_of("game.live_roads") != null and gc.live_pop.control_of("game.live_roads_enable") == null, "Live ▾ has the switch and a state line, and no button of live roads' own")
	check(acts.available("game.live_roads")["ok"], "the switch works while Live terrain is on")
	var n := gc.live_count()
	acts.run("game.live_roads")
	check(not ov.roads.enabled and gc.live_btn.text == "Live · %d on" % (n - 1) and ov.roads.chip_text() == "Live roads: off", "Live roads off: the service and the count follow")
	acts.run("game.live_roads")
	check(ov.roads.enabled and gc.live_btn.text == "Live · %d on" % n, "and on again")
	ov.terrain.set_enabled(false)
	check(not acts.available("game.live_roads")["ok"] and str(acts.available("game.live_roads")["reason"]).contains("Live terrain"), "greyed with the reason when Live terrain is off: " + str(acts.available("game.live_roads")["reason"]))
	ov.terrain.set_enabled(true)
	var rows := func() -> Array:
		return main.ctx.messages.problems("game").filter(func(p: Dictionary) -> bool: return str(p["text"]).begins_with("Live roads"))
	var hook_rows := func() -> Array:
		return main.ctx.messages.problems("game").filter(func(p: Dictionary) -> bool: return str(p["text"]) == GameLink.OLD_MOD)
	var toasts0: int = main.ctx.messages.history().size() if main.ctx.messages.has_method("history") else 0
	ov.roads.dll = "gate"  # the game switched live roads off itself (its jc3mod.ini is only a kill switch): a quiet line, no row, no toast, no button
	ov.roads.why = "live road writes are off: set [live_roads] set=1 in jc3mod.ini"
	ov.roads.changed.emit()
	gc.live_pop.refresh()
	check((rows.call() as Array).is_empty() and (hook_rows.call() as Array).is_empty() and ((main.ctx.messages.history().size() == toasts0) if main.ctx.messages.has_method("history") else true),
		"switched off by the game: no Problems row and no toast")
	check(ov.roads.chip_text() == "Live roads: not live (switched off in the game)" and gc.live_pop.texts().has("not live (switched off in the game)") and gc.live_pop.control_of("game.live_roads_enable") == null,
		"the one quiet line is in the chip and on Live ▾: " + str(gc.live_pop.texts()))
	check(ov.roads.chip_tooltip().begins_with("Live roads are switched off in the game itself"), "and its tooltip: " + ov.roads.chip_tooltip().get_slice("\n", 0))
	var line_tip := ""
	for pr: Dictionary in gc.live_pop._rows:
		if pr["kind"] == "line" and (pr["label"] as Label).text == "not live (switched off in the game)":
			line_tip = (pr["label"] as Label).tooltip_text
	check(line_tip.begins_with("Live roads are switched off in the game itself"), "Live ▾'s state line carries that sentence as its tooltip (a user can read it there): " + line_tip.get_slice("\n", 0))
	ov.roads.dll = "old"  # a mod older than this editor: ONE message for the whole live link, not a live-roads one
	ov.roads.why = GameLink.OLD_MOD
	ov.roads.changed.emit()
	check((hook_rows.call() as Array).size() == 1 and (rows.call() as Array).is_empty(), "an old mod: one Game link problem with the one message, no 'Live roads' row: " + str(main.ctx.messages.problems("game")))
	check(main.ctx.messages.last()["level"] == Messages.WARNING and str(main.ctx.messages.last()["text"]) == GameLink.OLD_MOD, "... and one warning toast")
	toasts0 = main.ctx.messages.history().size() if main.ctx.messages.has_method("history") else 0
	ov.roads.changed.emit()
	check((main.ctx.messages.history().size() == toasts0) if main.ctx.messages.has_method("history") else true, "the same message toasts once")
	ov.terrain._dll_off = "unknown command: lt"  # the terrain says the same: still one row, not two
	ov.terrain.changed.emit()
	check((hook_rows.call() as Array).size() == 1 and ov.terrain.hook_old(), "Live terrain and Live roads both old: still the one row")
	ov.roads.dll = "ok"
	ov.roads.why = ""
	ov.roads.changed.emit()
	check((hook_rows.call() as Array).size() == 1, "Live terrain alone is enough for the one message")
	ov.terrain._dll_off = ""
	ov.terrain.changed.emit()
	check((rows.call() as Array).is_empty() and (hook_rows.call() as Array).is_empty(), "the problem goes with its state")
	var sha := "ab".repeat(20)
	ov.roads.graph_sha1 = sha
	check(PlayFlow.live_plan_args(main.map) == ["--live", "global/roadgraph.roadgraphc=" + sha], "the settle's plan gets the sha1 of the graph the game holds: " + str(PlayFlow.live_plan_args(main.map)))
	ov.roads.graph_sha1 = ""
	check(PlayFlow.live_plan_args(main.map).is_empty(), "nothing held: no `--live` argument")
	var plan_job: Dictionary = PlayFlow.plan_job("inst", "bd", main.map)  # R2a: the live plan job's `before` step (the game is not there: nothing to ask, the step still says ok)
	var plan_base: Array = (plan_job["args"] as Array).duplicate()
	check((plan_job["before"] as Callable).is_valid() and not plan_base.has("--live"), "the live plan job has the step, and no `--live` before it ran")
	var plan_ok: Array = []
	ov.roads.graph_sha1 = sha
	(plan_job["before"] as Callable).call(func(ok: bool, why := "") -> void: plan_ok.append(ok))
	check(ov.bake.before_new.is_valid() and ov.bake.before_new.get_object() == ov.roads and ov.bake.before_new.get_bound_arguments() == ["inst", "bd"], "the roads that are gone leave before the build's new ground comes")
	check(plan_ok == [true] and plan_job["args"] == plan_base + ["--live", "global/roadgraph.roadgraphc=" + sha], "the step fills in the --live arguments and says ok: " + str((plan_job["args"] as Array).slice(-2)))
	ov.roads.graph_sha1 = ""
	ov.roads.graph_support = "gate"
	ov.roads.changed.emit()
	check((rows.call() as Array).is_empty() and (hook_rows.call() as Array).is_empty() and not ov.roads.hook_old(), "only the graph switched off by the game: no Problems row at all (the graph just waits for the settle)")
	ov.roads.graph_support = "old"
	ov.roads.changed.emit()
	check((hook_rows.call() as Array).size() == 1 and ov.roads.hook_old(), "a mod without `rl graph` is an old mod too: the one message")
	ov.roads.graph_support = "unknown"
	ov.roads.changed.emit()
	# RL-5c: every build job carries the release step, and a settle that was refused before its build started says why
	var bj: Dictionary = main.build_play._build_job()
	check((bj["before"] as Callable).is_valid() and (bj["before"] as Callable) == PlayFlow.before_build(main.map), "Build, Play and the settle all start their build with the release step")
	var rel: Array = []
	(bj["before"] as Callable).call(func(ok: bool, why := "") -> void: rel.append(ok))
	check(rel == [true], "which lets the build go at once when no road layer is bound")
	var bpl: BuildPlay = main.build_play
	bpl.settle_ctl.finished([{"title": "build x", "lines": PackedStringArray(["the road worker said no"]), "exit": -2, "before_error": "the road worker said no"}], false)
	var stopped := "Settle stopped: the road worker said no. Your next edit tries again."
	check(bpl.log_pane.banner != null and str(bpl.log_pane.banner.text) == stopped, "the settle says it did not start, and why: " + (str(bpl.log_pane.banner.text) if bpl.log_pane.banner != null else "?"))
	check(ov.terrain.settle_failed and ov.terrain.settle_status() == stopped, "and stays stopped (no retry): " + ov.terrain.settle_status())
	check(main.ctx.messages.last()["level"] == Messages.WARNING and str(main.ctx.messages.last()["text"]) == stopped, "once, as a message (the settle itself is quiet)")
	var ok_job := [{"title": "build x", "lines": PackedStringArray(), "exit": 0}]
	bpl.settle_ctl.finished(ok_job, true)
	check(main.ctx.messages.last()["level"] == Messages.SUCCESS and str(main.ctx.messages.last()["text"]).begins_with("Settled: the live edits"), "R3: a settle with nothing waiting says Settled")
	var behind_cb := func(_ok: bool) -> void: ov.terrain.settle_pending = true  # (what the road feed does when the settle ends with an edit held)
	ov.terrain.settle_ended.connect(behind_cb)
	bpl.settle_ctl.finished(ok_job, true)
	ov.terrain.settle_ended.disconnect(behind_cb)
	check(main.ctx.messages.last()["level"] == Messages.INFO and str(main.ctx.messages.last()["text"]) == SettleController.SETTLED_BEHIND and str(bpl.log_pane.banner.text) == SettleController.SETTLED_BEHIND,
		"R3: with an edit waiting it does not say Settled: " + str(main.ctx.messages.last()["text"]))
	ov.terrain.settle_pending = false
	bpl.settle_ctl.finished([{"title": "build x", "lines": PackedStringArray(["the road worker said no"]), "exit": -2, "before_error": "the road worker said no"}], false)
	ov.terrain.settle_pending = true
	ov.terrain.changed.emit()
	var live_status: LiveStatus = main.shell.status_section("state").get_node("live_status")
	check(live_status.visible and live_status.text == stopped and gc.settle_line() == stopped, "the status bar and the Live popover say it: " + live_status.text)
	var any_building: String = main.ctx.doc.ids_of_kind("building")[0]
	for i in 3:
		await process_frame  # (the service's own frames connect it to the document)
	main.ctx.doc.set_property(any_building, "name", "renamed")
	check(not ov.terrain.settle_failed and gc.settle_line() != stopped, "an edit of the project re-arms it, through the real wiring")
	var vv: Validator = main.ctx.validator
	vv.publish("roads", [{"rule": "road.flat", "severity": "error", "text": "not flat across 36 m", "entity": "", "pos": null, "field": "points", "fixes": []}])
	vv.flush()
	check(ov.terrain.settle_wait == SettleController.ROADS_FIRST and gc.settle_line() == "Settle waits: fix the road problems first (Problems)",
		"an error row of the road check, through the real wiring: " + gc.settle_line())
	check(live_status.visible and live_status.text == gc.settle_line(), "the status bar says it too: " + live_status.text)
	vv.publish("roads", [])
	vv.flush()
	check(ov.terrain.settle_wait == "" and not gc.settle_line().begins_with("Settle waits"), "the row is gone: it waits for nothing")
	ov.link.state = GameLink.OFFLINE
	ov.link.link_state.emit("offline")
	host.queue_free()
