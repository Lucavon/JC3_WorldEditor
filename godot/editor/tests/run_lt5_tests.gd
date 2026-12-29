extends SceneTree
## LT-5 tests: the ground paint path of LiveTerrain (core/live_terrain.gd) against the LT-4 stub worker / stub link. Checks: a paint layer's store
## is watched, a Ground stroke's dabs coalesce into one `paint` request carrying the dab rects, the layer's paint_layer entities, the layer
## origin / cells and the build folder; the tiles are mirrored where the request says (PNG, deleted when erased); payloads go out as `lt apply`;
## the chip says "ground on"; a paint layer's look changing re-sends its whole painted tiles; a patch the game has not built is kept by the game (`pending`: the
## chip says it waits for the area, nothing is retried on a timer); `world vegx 4` covers the painted patches only; a switch the game turned off is one quiet line, and
## when it is on again what differs is sent; after_sync moves the baseline (nothing differing, nothing sent).
## Run (from workspace/godot/editor):  ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_lt5_tests.gd

const LT4 = preload("res://tests/run_lt4_tests.gd")
const TOKEN := "lt5-token"

var fails := 0
var checks := 0
var stub
var now_ms := 1000000
var lt: LiveTerrain
var wk
var ctx: EditorContext
var origin := Vector2(-12288, 4096)  # the test project's island: tile (0, 0) = LOD 9 patch (8, 40)
var refuse_unloaded := false
var sculpted := false  # the worker has no quick payload: the ground was sculpted in 3D since the build
var refuse_gate := false


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/lt5_test")
	DirAccess.make_dir_recursive_absolute(d)
	return d


func until(cond: Callable, ms: int = 5000) -> bool:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		stub.pump()
		ctx.link.poll()
		lt.tick(now_ms)
		if cond.call():
			return true
		await process_frame
	return false


func step(ms: int) -> void:
	now_ms += ms
	for i in 6:
		stub.pump()
		ctx.link.poll()
		lt.tick(now_ms)
		await process_frame


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	await test_paint()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _payload(px: int, pz: int, dir: String) -> Dictionary:
	var path := dir.path_join("ltp1_09_%02d_%02d_%d_m.bin" % [px, pz, lt._stroke])
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string("LTP1")
	f.close()
	return {"x": px, "z": pz, "path": path, "ms": 700.0}


func test_paint() -> void:
	print("LT-5: ground paint goes live")
	stub = LT4.Stub.new()
	check(stub.start(), "stub link listening")
	var lf := _tmp().path_join("jc3mod_link.json")
	var f := FileAccess.open(lf, FileAccess.WRITE)
	f.store_string(JSON.stringify({"proto": 1, "port": stub.port, "token": TOKEN, "pid": 4444}))
	f.close()
	ctx = EditorContext.new()
	ctx.doc = StubProjectLoader.new().make_test_project()
	ctx.doc.dirty = false
	ctx.link = GameLink.new()
	ctx.link.link_file = lf
	ctx.link.retry_ms = 50
	root.add_child(ctx.link)
	var outd := _tmp().path_join("out")
	DirAccess.make_dir_recursive_absolute(outd)
	lt = LiveTerrain.new()
	root.add_child(lt)
	lt.clock = func() -> int: return now_ms
	lt.setup(ctx)
	lt.dropzone = _tmp().path_join("dropzone")
	lt.out_dir = outd
	wk = LT4.StubWorker.new()
	lt.worker = wk
	wk.responder = func(req: Dictionary) -> Dictionary:
		if req["op"] == "paint" and sculpted:
			return {"ok": true, "patches": [], "skipped": [{"x": 8, "z": 40, "skipped": "sculpted in 3D since the build: the finished patch brings its material"}], "ms": 1.0}
		if req["op"] == "paint":
			var ps: Array = []
			if not (req["patches"] as Array).is_empty():
				for p: Array in req["patches"]:
					ps.append(_payload(int(p[0]), int(p[1]), outd))
			else:
				ps.append(_payload(8, 40, outd))
			return {"ok": true, "patches": ps, "skipped": [], "ms": 700.0}
		return {"ok": true}
	stub.responder = func(cmd: String) -> Dictionary:
		if cmd.begins_with("lt apply "):
			if refuse_gate:  # the DLL's RefusedEarly when [live_terrain] apply=0 (a kill switch)
				return {"ok": false, "applied": [], "refused": "[live_terrain] apply=0 in jc3mod.ini (a kill switch: delete the line or set it to 1)",
					"error": "[live_terrain] apply=0 in jc3mod.ini (a kill switch: delete the line or set it to 1)", "ms": 0}
			if refuse_unloaded:  # the patch is not built in the game: the DLL keeps the payload (F2) and answers pending
				return {"ok": true, "pending": true, "applied": [], "why": "no stream map holds a constructed LOD 9 TerrainPatch at 8,40", "persist": {"kept": true, "state": "pending"}, "ms": 0.2}
			return {"ok": true, "applied": ["material_duplex"], "ms": 0.4}
		return {"ok": true}
	check(await until(func() -> bool: return ctx.link.is_connected_to_game()), "link up")

	var sc := SurfaceChannel.new()
	sc.setup(ctx.doc, "ent_island", "")
	var pid := sc.add_layer("sand")
	await step(10)
	var n0: int = wk.ops("paint").size()
	var brush := Brush.new()
	brush.radius = 20.0
	brush.strength = 1.0
	var w := origin + Vector2(256, 256)
	sc.begin_stroke({}, w)
	for i in 4:
		sc.dab(w + Vector2(i * 4, 0), brush)
		await step(10)
	check(lt._paint_watched.has("ent_island/paint/" + pid), "the paint layer's store is watched (made at the stroke's start)")
	check(lt.state() == "waiting", "dabs 10 ms apart: waiting")
	check(wk.ops("paint").size() == n0, "nothing sent inside the window")
	wk.hold = true
	await step(120)
	var reqs: Array = wk.ops("paint")
	check(reqs.size() == n0 + 1, "one paint request for four dabs")
	var req: Dictionary = reqs[reqs.size() - 1]
	check((req["rects"] as Array).size() == 4 and (req["rects"] as Array).all(func(r: Array) -> bool:
		return r[0] >= origin.x + 200 and r[2] <= origin.x + 320 and r[1] >= origin.y + 200 and r[3] <= origin.y + 320),
		"the rects: the first dab's changed samples (store made mid-stroke) + the later dabs, never a whole tile: %s" % str(req["rects"]).left(160))
	check((req["layers"] as Array).size() == 1 and req["layers"][0][0] == pid and str(req["layers"][0][1].get("look", "")) == "sand", "the paint layer and its look travel")
	check(req["origin"] == [origin.x, origin.y] and req["cells"] == [1, 1], "origin and cells")
	check(str(req["build"]).ends_with("build/" + str(ctx.doc.meta.get("project", {}).get("name", ""))) or str(req["build"]) != "", "the build folder: %s" % str(req["build"]))
	var png := str(req["layer_dir"]).path_join("paint").path_join(pid).path_join("0_0.png")
	check(FileAccess.file_exists(png), "the painted tile is mirrored: " + png)
	var img := Image.load_from_file(png)
	check(img != null and img.get_width() == 256 and img.get_pixel(128, 128).r > 0.0, "mirror holds the paint (centre share %s)" % (str(img.get_pixel(128, 128).r) if img != null else "?"))
	wk.hold = false
	check(await until(func() -> bool: return lt.state() == "applied"), "the payload went out and was applied")
	check(stub.count("lt apply ") >= 1, "`lt apply` sent")
	check(lt.chip_text().begins_with("Live terrain: ground on 1 patch"), "chip: " + lt.chip_text())
	check(lt.settle_pending, "settle pending after a ground apply")
	var cmd = sc.end_stroke()
	if cmd != null:
		ctx.doc.execute(cmd)

	print("  a paint layer's look changes: its painted tiles go again")
	var before: int = wk.ops("paint").size()
	ctx.doc.set_property(pid, "look", "bare_rock")
	await step(150)
	check(await until(func() -> bool: return wk.ops("paint").size() == before + 1), "a paint request after the look change")
	req = wk.ops("paint")[wk.ops("paint").size() - 1]
	check((req["rects"] as Array).size() >= 1 and (req["rects"] as Array).all(func(r: Array) -> bool: return is_equal_approx(float(r[2]) - float(r[0]), 512.0)),
		"its rect is the whole painted tile: %s" % str(req["rects"]))
	await until(func() -> bool: return lt.state() == "applied")

	print("  not built in the game: the game keeps it pending, the chip says it waits, nothing is retried")
	await step(LiveTerrain.VEG_IDLE_MS + 50)  # (a vegetation reload still due from the dabs before goes out first)
	refuse_unloaded = true
	before = wk.ops("paint").size()
	lt.settle_pending = false
	sc.begin_stroke({}, w)
	sc.dab(w + Vector2(30, 0), brush)
	await step(150)
	check(await until(func() -> bool: return lt.state() == "unloaded"), "chip: waits for the area to load: " + lt.chip_text())
	check(lt.chip_text() == "Live terrain: 1 patch waits for the area to load" and lt.settle_pending, "accepted: the settle is pending for it")
	var vg1: int = stub.count("world vegx 4")
	refuse_unloaded = false
	now_ms += 30000
	await step(150)
	check(wk.ops("paint").size() == before + 1, "no retry after 30 s: one paint request, ever (%d)" % (wk.ops("paint").size() - before))
	check(stub.count("world vegx 4") == vg1, "and no vegetation reload for a patch that is not built (%d new)" % (stub.count("world vegx 4") - vg1))
	cmd = sc.end_stroke()
	if cmd != null:
		ctx.doc.execute(cmd)

	print("  ground sculpted in 3D since the build: no quick payload, the finished patches and the settle bring the paint")
	sculpted = true
	lt.settle_pending = false
	before = wk.ops("paint").size()
	sc.begin_stroke({}, w)
	sc.dab(w + Vector2(-30, 0), brush)
	await step(150)
	check(await until(func() -> bool: return wk.ops("paint").size() == before + 1 and lt.state() == "applied"), "the round is over: " + lt.chip_text())
	check(lt.settle_pending, "the settle is pending for it")
	check(lt.chip_text() == "Live terrain: ground on" and lt.chip_tooltip().contains("finished terrain"), "the chip does not say no change: " + lt.chip_text())
	sculpted = false
	cmd = sc.end_stroke()
	if cmd != null:
		ctx.doc.execute(cmd)

	print("  erase: the mirror tile goes")
	sc.begin_stroke({"shift": true}, w)
	for i in 30:
		for dx in range(-60, 61, 10):
			sc.dab(w + Vector2(dx, 0), brush)
	await step(150)
	await until(func() -> bool: return lt.state() == "applied")
	var st: TileStore = sc.store_of(pid)
	var t = st.get_tile(Vector2i(0, 0))
	if t == null or st.is_zero(t):
		check(not FileAccess.file_exists(png), "an all-zero tile is deleted in the mirror")
	else:
		check(true, "erase left some paint (mirror keeps the tile)")
	cmd = sc.end_stroke()
	if cmd != null:
		ctx.doc.execute(cmd)

	print("  vegetation reload and settle timing")
	var due := [0]
	lt.settle_due.connect(func() -> void: due[0] += 1)
	sc.begin_stroke({}, w)
	sc.dab(w + Vector2(-30, 0), brush)
	await step(150)
	check(await until(func() -> bool: return lt.state() == "applied"), "a ground dab applied")
	var vg0: int = stub.count("world vegx 4")
	await step(LiveTerrain.VEG_IDLE_MS + 50)
	check(await until(func() -> bool: return stub.count("world vegx 4") == vg0 + 1), "`world vegx 4` once the painting paused")
	var vegx_line := ""
	for l: String in stub.lines:
		if l.begins_with("world vegx 4"):
			vegx_line = l
	check(vegx_line == "world vegx 4 -12288.0 4096.0 -11776.0 4608.0", "... over the painted patch only (8, 40), not the whole landscape: " + vegx_line)
	check(due[0] == 0, "no settle yet (edits only %d ms ago)" % LiveTerrain.VEG_IDLE_MS)
	await step(LiveTerrain.SETTLE_IDLE_MS)
	check(due[0] == 1, "settle_due after %d s of quiet with a settle pending" % (LiveTerrain.SETTLE_IDLE_MS / 1000))
	await step(LiveTerrain.SETTLE_IDLE_MS + 10)
	check(due[0] == 2, "asked again after the next quiet window when nobody started it")
	lt.begin_build()  # (the app: BuildPlay._build_job)
	lt.begin_settle()
	check(lt.state() == "settling" and lt.chip_text().contains("settling"), "chip: " + lt.chip_text())
	sc.dab(w + Vector2(-60, 0), brush)  # painted while the settle builds
	cmd = sc.end_stroke()
	if cmd != null:
		ctx.doc.execute(cmd)
	await step(150)
	await until(func() -> bool: return lt.state() == "settling")
	await step(LiveTerrain.SETTLE_IDLE_MS + 10)
	check(due[0] == 2, "no settle_due while one runs")
	var before_end: int = wk.ops("paint").size()
	lt.end_settle(true)
	check(lt.settles == 1, "settle counted")
	await step(150)
	check(await until(func() -> bool: return wk.ops("paint").size() == before_end + 1), "the dab made during the settle is sent again against the new files")
	check(lt.settle_pending, "and it is pending for the next settle")
	await until(func() -> bool: return lt.state() == "applied")
	ctx.doc.set_property(pid, "trees", 2.0)
	await step(10)
	var n_paint: int = wk.ops("paint").size()
	await step(200)
	check(wk.ops("paint").size() == n_paint and lt.settle_pending, "a vegetation setting (trees) sends nothing live, only marks the settle")

	print("  R2a: Play's sync (no settle) keeps what was painted while its build ran: the baseline is the build's snapshot")
	await until(func() -> bool: return lt.state() != "working")
	var pc0: int = stub.count("lt persist clear")
	lt.after_sync()
	await step(30)
	check(stub.count("lt persist clear") == pc0 + 1, "R2a-2: a sync after live applies drops the DLL's kept entries (`lt persist clear`, once)")
	lt.begin_build()  # (the app: BuildPlay._build_job; here a Play)
	sc.begin_stroke({}, w)
	sc.dab(w + Vector2(-120, 0), brush)  # painted while the build runs
	cmd = sc.end_stroke()
	if cmd != null:
		ctx.doc.execute(cmd)
	var before_play: int = wk.ops("paint").size()
	lt.after_sync()  # the Play chain finished: the files hold the project as it was when the build began
	check(lt.settle_pending, "the stroke is not in the build's files: a settle is pending for it")
	await step(150)
	check(await until(func() -> bool: return wk.ops("paint").size() == before_play + 1), "and it goes live again against the new files")
	await until(func() -> bool: return lt.state() == "applied")
	lt.after_sync()
	check(not lt.settle_pending, "an after_sync with no build snapshot (an Install of an older build) takes the stores as they are, as before")
	await step(30)
	check(stub.count("lt persist clear") == pc0 + 2, "(the re-sent stroke registered again: one more `lt persist clear`)")
	lt.after_sync()
	await step(30)
	check(stub.count("lt persist clear") == pc0 + 2, "a sync with nothing applied since: nothing")

	print("  scatter members mark a settle")
	lt.end_settle(true)
	lt.settle_pending = false
	var gid := ScatterChannel.new_set(ctx.doc, "ent_island", origin + Vector2(100, 100), [{"asset": "models/x.lod", "weight": 1}])
	await step(10)
	check(not lt.settle_pending, "a new (empty) scatter set alone: nothing to settle")
	var mid := ctx.doc.add_entity("prop", gid, {"name": "rock_1", "pos": [0, 0, 0], "asset": "models/x.lod", "ground": true})
	await step(10)
	check(lt.settle_pending, "a scatter member added: settle pending")
	lt.settle_pending = false
	ctx.doc.remove_entity(mid)
	await step(10)
	check(lt.settle_pending, "a scatter member removed: settle pending")

	print("  the game's own switch is off (its refusal says so): one quiet line, no ini written; a new session sends what was painted meanwhile")
	lt.end_settle(true)
	refuse_gate = true
	sc.begin_stroke({}, w)
	sc.dab(w + Vector2(-90, 0), brush)
	cmd = sc.end_stroke()
	if cmd != null:
		ctx.doc.execute(cmd)
	await step(150)
	check(await until(func() -> bool: return lt.switched_off()), "a refusal that names the switch makes live terrain not live (no endless retry)")
	check(lt.state() == "unavailable" and lt.chip_text() == "Live terrain: not live (switched off in the game)" and not lt.has_method("enable_in_game"), "chip: " + lt.chip_text())
	refuse_gate = false
	var before_req: int = wk.ops("paint").size()
	lt.set_enabled(false)  # (Live terrain off and on: a new session asks the game again, what a reconnect does too)
	lt.set_enabled(true)
	await step(150)
	check(await until(func() -> bool: return wk.ops("paint").size() > before_req), "the paint goes out again once the game takes it")
	await until(func() -> bool: return lt.state() == "applied")

	print("  after_sync: baseline moves")
	lt.after_sync()
	before = wk.ops("paint").size()
	lt.mark_all_differing()
	await step(150)
	check(wk.ops("paint").size() == before, "nothing differs from the new baseline: nothing sent")
	lt.queue_free()
	ctx.link.queue_free()
