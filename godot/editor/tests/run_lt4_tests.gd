extends SceneTree
## LT-4 tests: LiveTerrain (core/live_terrain.gd) against a stub worker (answers `delta` / `resend` like tools/re/lt_live.py serve) and a stub link
## (answers `lt apply PATH` / `lt revert` like the live_terrain DLL feature), plus the real LiveTerrainWorker process on `info` and a no-op delta.
## Checks: a 512 m tile is exactly one LOD 9 patch (tile mapping), a stroke's dabs are coalesced (~100 ms) into one request while the worker is
## busy later changes wait, payload files go out as `lt apply`, the chip states (ready / waiting / working / applied / refused / unloaded /
## not live / no game / off), stale base -> `ack false` + resend (+ `lt revert` the second time), patches the game has not loaded are retried,
## a DLL without apply=1 switches live off, undo marks tiles again, Live off / on resends the differing tiles, after_sync moves the baseline.
## Run (from workspace/godot/editor):  ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_lt4_tests.gd

const TOKEN := "lt4-token"

var fails := 0
var checks := 0
var stub: Stub
var now_ms := 1000000
var lt: LiveTerrain
var wk: StubWorker
var ctx: EditorContext
var h: HeightChannel
var origin := Vector2(-12288, 4096)  # the test project's island: tile (0, 0) = LOD 9 patch (8, 40)


class Stub:
	extends RefCounted
	var server := TCPServer.new()
	var port := 0
	var peers: Array = []
	var lines: Array = []  # every command line received (without the #id)
	var responder := Callable()  # (cmd line) -> reply dictionary (without id)
	var slow := ""  # commands that begin with this get no answer until answer_slow() (the game is still at it)
	var waiting: Array = []  # [peer, id, cmd]

	func start() -> bool:
		if server.listen(0, "127.0.0.1") != OK:
			return false
		port = server.get_local_port()
		return true

	func pump() -> void:
		while server.is_connection_available():
			peers.append({"peer": server.take_connection(), "buf": PackedByteArray(), "hello": false})
		for p in peers:
			var peer: StreamPeerTCP = p["peer"]
			peer.poll()
			if peer.get_status() != StreamPeerTCP.STATUS_CONNECTED:
				continue
			var n := peer.get_available_bytes()
			if n > 0:
				p["buf"].append_array(peer.get_data(n)[1])
			while p["buf"].find(10) >= 0:
				var nl: int = p["buf"].find(10)
				var line: String = p["buf"].slice(0, nl).get_string_from_utf8()
				p["buf"] = p["buf"].slice(nl + 1)
				_line(p, line)

	func _line(p: Dictionary, line: String) -> void:
		if not p["hello"]:
			p["hello"] = true
			_send(p["peer"], {"ok": true, "proto": 1, "pid": 4444})
			return
		var sp := line.find(" ")
		var id := int(line.substr(1, sp - 1))
		var cmd := line.substr(sp + 1)
		lines.append(cmd)
		if slow != "" and cmd.begins_with(slow):
			waiting.append([p["peer"], id, cmd])
			return
		var reply := {"ok": true}
		if responder.is_valid():
			reply = responder.call(cmd)
		reply["id"] = id
		_send(p["peer"], reply)

	func answer_slow(reply: Dictionary) -> void:
		slow = ""
		for w: Array in waiting:
			var r := reply.duplicate()
			r["id"] = w[1]
			_send(w[0], r)
		waiting.clear()

	func count(prefix: String) -> int:
		return lines.filter(func(l: String) -> bool: return l.begins_with(prefix)).size()

	func _send(peer: StreamPeerTCP, d: Dictionary) -> void:
		peer.put_data((JSON.stringify(d) + "\n").to_utf8_buffer())


## The worker's side of the protocol, answered by `responder(req)` at the next poll (or when released).
class StubWorker:
	extends RefCounted
	var reqs: Array = []
	var held: Array = []
	var hold := false
	var responder := Callable()
	var stopped := false

	func request(req: Dictionary, cb: Callable) -> void:
		reqs.append(req)
		held.append([req, cb])

	func poll() -> void:
		if hold:
			return
		var todo := held
		held = []
		for e: Array in todo:
			var reply: Dictionary = responder.call(e[0]) if responder.is_valid() else {"ok": true}
			if (e[1] as Callable).is_valid():
				(e[1] as Callable).call(reply)

	func stop() -> void:
		stopped = true

	func ops(op: String) -> Array:
		return reqs.filter(func(r: Dictionary) -> bool: return r["op"] == op)


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/lt4_test")
	DirAccess.make_dir_recursive_absolute(d)
	return d


## Pumps the stub, the link and the service until cond() or 5 s of wall time.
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


## Advance the fake clock and let everything in flight finish.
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
	test_mapping()
	await test_cycle()
	await test_worker_process()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_mapping() -> void:
	print("LT-4: a 512 m tile is one LOD 9 patch")
	check(LiveTerrain.patch_of(origin, Vector2i(0, 0)) == Vector2i(8, 40), "island origin (-12288, 4096) tile (0, 0) = patch (8, 40)")
	check(LiveTerrain.patch_of(origin, Vector2i(3, 5)) == Vector2i(11, 45), "tile (3, 5) = patch (11, 45)")
	check(LiveTerrain.patch_of(Vector2(-16384, -16384), Vector2i(0, 0)) == Vector2i(0, 0) and LiveTerrain.patch_of(Vector2(16384 - 512, 16384 - 512), Vector2i(0, 0)) == Vector2i(63, 63), "the world corners are patches (0, 0) and (63, 63)")
	check(LiveTerrain.patch_of(Vector2(16384 - 512, 0), Vector2i(1, 0)) == Vector2i(-1, -1), "off the world grid: no patch")
	check(LiveTerrain.patch_of(Vector2(-12288 + 100, 4096), Vector2i(0, 0)) == Vector2i(-1, -1), "an origin off the 512 m grid: no patch")
	var ts := LiveTerrain.tiles_of(Rect2(origin + Vector2(224, 224), Vector2(64, 64)), origin)
	check(ts == [Vector2i(0, 0)], "a dab inside one tile touches one tile")
	ts = LiveTerrain.tiles_of(Rect2(origin + Vector2(480, 480), Vector2(64, 64)), origin)
	check(ts.size() == 4 and Vector2i(1, 1) in ts, "a dab on a tile corner touches four tiles: %s" % str(ts))
	ts = LiveTerrain.tiles_of(Rect2(origin, Vector2(512, 512)), origin)
	check(ts == [Vector2i(0, 0)], "a whole tile rect (undo) touches just that tile")


func test_cycle() -> void:
	print("LT-4: the cycle")
	stub = Stub.new()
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
	ctx.project = {"build": _tmp()}
	var dz := _tmp().path_join("dropzone")
	var pdir := dz.path_join("terrain/jc3/patches")
	DirAccess.make_dir_recursive_absolute(pdir)
	for p: Array in [[8, 40], [9, 40], [8, 41]]:
		var pf := FileAccess.open(pdir.path_join("patch_09_%02d_%02d.streampatch" % p), FileAccess.WRITE)
		pf.store_string("x")
		pf.close()
	var outd := _tmp().path_join("out")
	DirAccess.make_dir_recursive_absolute(outd)
	lt = LiveTerrain.new()
	root.add_child(lt)
	lt.clock = func() -> int: return now_ms
	lt.setup(ctx)
	lt.dropzone = dz
	lt.out_dir = outd
	wk = StubWorker.new()
	lt.worker = wk
	wk.responder = func(req: Dictionary) -> Dictionary:
		if req["op"] == "delta":
			return {"ok": true, "patches": (req["tiles"] as Array).map(func(t: Dictionary) -> Dictionary: return _payload(int(t["x"]), int(t["z"]), outd)), "ms": 120.0}
		if req["op"] == "resend":
			return {"ok": true, "patches": (req["patches"] as Array).map(func(p: Dictionary) -> Dictionary: return _payload(int(p["x"]), int(p["z"]), outd)), "ms": 100.0}
		return {"ok": true}
	stub.responder = func(cmd: String) -> Dictionary:
		if cmd.begins_with("lt apply "):
			return {"ok": true, "applied": ["positions"], "ms": 1.7}
		return {"ok": true}
	var changed_n := [0]
	lt.changed.connect(func() -> void: changed_n[0] += 1)

	check(lt.state() == "no_game" and lt.chip_text() == "Live terrain: no game", "no game yet: the chip says so")
	check(await until(func() -> bool: return ctx.link.is_connected_to_game()), "link up")
	check(lt.state() == "ready" and lt.chip_text() == "Live terrain: ready", "connected, nothing sculpted: ready")

	h = HeightChannel.new()
	h.setup(ctx.doc, "ent_island", "", "")
	await step(10)
	check(lt._watched.has("ent_island/sculpt"), "the layer's sculpt store is watched")
	var brush := Brush.new()
	brush.radius = 32.0
	brush.strength = 1.0
	var w := origin + Vector2(256, 256)

	print("  coalescing")
	h.begin_stroke({}, w)
	for i in 5:
		h.dab(w + Vector2(i * 4, 0), brush)
		await step(10)
	check(lt.state() == "waiting" and lt.chip_text() == "Live terrain: waiting...", "dabs 10 ms apart: waiting, nothing sent yet")
	check(wk.ops("delta").is_empty(), "no request inside the 100 ms window")
	wk.hold = true
	await step(120)
	check(wk.ops("delta").size() == 1, "one request after the window for five dabs")
	var req: Dictionary = wk.ops("delta")[0]
	var tl: Array = req["tiles"]
	check(tl.size() == 1 and int(tl[0]["x"]) == 8 and int(tl[0]["z"]) == 40, "the tile is LOD 9 patch (8, 40)")
	check(tl[0]["base"] == null and (tl[0]["cur"] as PackedFloat32Array) == h.store.get_tile(Vector2i(0, 0)), "carries the sculpt now and no baseline (nothing built)")
	check(req["mode"] == "set" and req["out"] == outd, "mode set, payload folder given")
	check(lt.state() == "working" and lt.chip_text() == "Live terrain: working...", "chip: working while the worker computes")
	h.dab(w + Vector2(40, 0), brush)  # more while busy
	await step(150)
	check(wk.ops("delta").size() == 1, "busy: the new dab waits")
	wk.hold = false
	check(await until(func() -> bool: return lt.state() == "applied"), "the payload went out and was applied")
	check(stub.count("lt apply ") >= 1 and stub.lines.any(func(l: String) -> bool: return l.begins_with("lt apply ") and l.ends_with(".bin")), "`lt apply PATH` sent")
	check(lt.chip_text().begins_with("Live terrain: applied 1 patch, "), "chip: " + lt.chip_text())
	check(lt.settle_pending and "Settle pending" in lt.chip_tooltip(), "settle pending hint after an apply")
	check(not FileAccess.file_exists(outd.path_join("ltp1_09_08_40_1.bin")), "the consumed payload file is removed")
	check(await until(func() -> bool: return wk.ops("delta").size() == 2), "the change made while busy goes out right after (no second wait)")
	await until(func() -> bool: return lt.state() == "applied" and stub.count("lt apply ") == 2)
	end_stroke()

	print("  corner dab, two patches")
	var before := stub.count("lt apply ")
	var corner := origin + Vector2(512, 256)
	h.begin_stroke({}, corner)
	h.dab(corner, brush)
	end_stroke()
	await step(120)
	await until(func() -> bool: return stub.count("lt apply ") == before + 2)
	var tiles_sent: Array = (wk.ops("delta")[wk.ops("delta").size() - 1]["tiles"] as Array).map(func(t: Dictionary) -> Vector2i: return Vector2i(int(t["x"]), int(t["z"])))
	check(Vector2i(8, 40) in tiles_sent and Vector2i(9, 40) in tiles_sent, "a dab on the border sends both tiles %s" % str(tiles_sent))
	check(await until(func() -> bool: return lt.state() == "applied"), "both applied")
	check(lt.chip_text().begins_with("Live terrain: applied 2 patches, "), "chip: " + lt.chip_text())

	print("  stale base")
	var stale_n := [0]
	var stale_chips: Array = []  # the chip at each `lt apply` of the stale round (role-play 14.6: a send that is sent again is not a refusal)
	stub.responder = func(cmd: String) -> Dictionary:
		if cmd.begins_with("lt apply "):
			stale_n[0] += 1
			stale_chips.append([lt.chip_text(), lt.chip_tooltip(), lt.resending()])
			if stale_n[0] <= 2:
				return {"ok": false, "refused": "stale base: positions is 3505ddb0 in the game, payload base ccf74c9a (re-streamed or edited since; re-read and re-send)", "error": "refused"}
			return {"ok": true, "ms": 2.0}
		return {"ok": true}
	var acks_before := wk.ops("ack").size()
	h.begin_stroke({}, w)
	h.dab(w, brush)
	end_stroke()
	await step(120)
	check(await until(func() -> bool: return stub.count("lt revert 8 40") == 1), "second stale refusal: `lt revert 8 40`")
	check(await until(func() -> bool: return lt.state() == "applied" and stale_n[0] == 3), "third try applied (3 `lt apply`, 2 resends)")
	check(wk.ops("ack").size() - acks_before == 2 and not (wk.ops("ack")[acks_before]["ok"]), "the worker was told `ack false` after each refusal")
	check(wk.ops("resend").size() >= 2 and int(wk.ops("resend")[0]["patches"][0]["x"]) == 8, "payloads were asked again with `resend`, no tiles over the pipe")
	check(stale_chips.size() == 3 and not stale_chips[0][2] and stale_chips[1][2] and stale_chips[2][2], "`resending()` is true from the first stale answer until the round is over: " + str(stale_chips.map(func(c: Array) -> bool: return c[2])))
	check(str(stale_chips[1][0]) == "Live terrain: sending again (the game's ground changed)..." and str(stale_chips[2][0]) == str(stale_chips[1][0]) and not str(stale_chips[1][0]).contains("refused"),
		"while it is sent again the chip says so, never `refused`: " + str(stale_chips[1][0]))
	check(str(stale_chips[1][1]).contains("up to %d times; only a send that runs out is a refusal" % LiveTerrain.MAX_STALE) and not str(stale_chips[1][1]).contains("positions is"),
		"the tooltip says what the editor does: " + str(stale_chips[1][1]))
	check(not lt.resending() and lt.chip_text().begins_with("Live terrain: applied"), "taken at the third send: no refusal was ever shown: " + lt.chip_text())

	print("  stale forever")
	stub.responder = func(cmd: String) -> Dictionary:
		if cmd.begins_with("lt apply "):
			return {"ok": false, "refused": "stale base: positions is 3505ddb0 in the game, payload base ccf74c9a (re-streamed or edited since; re-read and re-send)", "error": "refused"}
		return {"ok": true}
	h.begin_stroke({}, w)
	h.dab(w, brush)
	end_stroke()
	await step(120)
	check(await until(func() -> bool: return lt.state() == "refused"), "three stale refusals in a row: refused")
	check(lt.chip_text() == "Live terrain: refused the game's ground kept changing", "chip (a send that ran out is a refusal, in words): " + lt.chip_text())
	check(lt.chip_tooltip().contains("the game's ground kept changing while it was sent (the settle brings the edit)") and lt.chip_tooltip().contains("Details: stale base: positions is 3505ddb0"),
		"the tooltip says what it means, the game's own text is in the details: " + lt.chip_tooltip().replace("\n", " / "))
	check(not lt._busy, "and the service is free again")

	print("  patch not built in the game: the DLL keeps it pending (accepted), and nothing is retried on a timer")
	var said: Array = []
	lt.message.connect(func(t: String) -> void: said.append(t))
	stub.responder = func(cmd: String) -> Dictionary:
		if cmd.begins_with("lt apply "):  # the DLL's answer for a patch outside its window or being rebuilt (rl8-settle.md 10): kept, applied by itself when the patch is back
			return {"ok": true, "pending": true, "lod": 9, "x": 8, "z": 40, "applied": [], "why": "no stream map holds a constructed LOD 9 TerrainPatch at 8,40",
				"persist": {"kept": true, "state": "pending", "totals": {"pending": 1}}, "ms": 0.3}
		return {"ok": true}
	lt.settle_pending = false
	h.begin_stroke({}, w)
	h.dab(w, brush)
	end_stroke()
	await step(120)
	check(await until(func() -> bool: return lt.state() == "unloaded"), "the game keeps the patch pending: the chip says it waits")
	check(lt.chip_text() == "Live terrain: 1 patch waits for the area to load", "chip: " + lt.chip_text())
	check(int(lt.last["waiting"]) == 1 and int(lt.last["patches"]) == 0 and (lt.last["refused"] as Array).is_empty() and lt.settle_pending, "accepted, not refused: the files still need the settle")
	check(lt.chip_tooltip().contains("applies it by itself when the area is there") and said.is_empty(), "the tooltip says the game applies it by itself, and nothing was said as a message: " + lt.chip_tooltip())
	var resends := wk.ops("resend").size()
	var deltas := wk.ops("delta").size()
	await step(30000)
	check(wk.ops("resend").size() == resends and wk.ops("delta").size() == deltas, "no retry, however long it waits (no timer)")
	print("  the world rect of a patch (the area `world vegx 4` covers after a paint or material round)")
	check(lt.patch_rects([Vector2i(8, 40)]) == [[-12288.0, 4096.0, -11776.0, 4608.0]], "a LOD 9 patch is a 512 m world rect: " + str(lt.patch_rects([Vector2i(8, 40)])))
	stub.responder = func(cmd: String) -> Dictionary:
		if cmd.begins_with("lt apply "):
			return {"ok": true, "applied": ["positions"], "ms": 1.7}
		return {"ok": true}

	print("  a mod OLDER than this editor refuses such a patch (no pending): the one old-mod message, no retry, no Live terrain advice")
	lt.set_enabled(false)  # (off and on: a new session forgets the above)
	lt.set_enabled(true)
	stub.responder = func(cmd: String) -> Dictionary:
		if cmd.begins_with("lt apply "):
			return {"ok": false, "refused": "no stream map holds a constructed LOD 9 TerrainPatch at 8,40", "error": "no stream map holds a constructed LOD 9 TerrainPatch at 8,40"}
		return {"ok": true}
	var said_old := said.size()
	h.begin_stroke({}, w)
	h.dab(w, brush)
	end_stroke()
	await step(120)
	check(await until(func() -> bool: return lt.state() == "unavailable"), "an old mod's not-loaded refusal switches live off")
	check(lt.hook_old() and lt.why == GameLink.OLD_MOD and lt.chip_tooltip().begins_with(GameLink.OLD_MOD + ".") and said.size() == said_old, "the one old-mod message: " + lt.chip_tooltip().replace("
", " / "))
	resends = wk.ops("resend").size()
	await step(10000)
	check(wk.ops("resend").size() == resends, "and it is not retried on a timer")
	lt.set_enabled(false)
	lt.set_enabled(true)

	print("  the game's own switch (a mod that reports no gates says so in its refusal): one quiet line, no message, nothing written")
	stub.responder = func(cmd: String) -> Dictionary:
		if cmd.begins_with("lt apply "):
			return {"ok": false, "error": "[live_terrain] apply=0 in jc3mod.ini (a kill switch: delete the line or set it to 1)"}
		return {"ok": true}
	said_old = said.size()
	h.begin_stroke({}, w)
	h.dab(w, brush)
	end_stroke()
	await step(120)
	check(await until(func() -> bool: return lt.state() == "unavailable"), "a refused command (not a refusal of the patch) switches live off")
	check(lt.switched_off() and not lt.hook_old() and lt.chip_text() == "Live terrain: not live (switched off in the game)" and said.size() == said_old, "the chip, and no message: " + lt.chip_text())
	check(lt.chip_tooltip().begins_with("Live terrain is switched off in the game itself (its jc3mod.ini)") and lt.chip_tooltip().contains("Details: [live_terrain] apply=0"), "the quiet line, the game's text as details: " + lt.chip_tooltip().replace("
", " / "))
	check(not lt.has_method("enable_in_game") and not lt.has_method("gate_off"), "there is no Enable step: the editor writes no ini for live terrain")
	var sent_n := wk.ops("delta").size()
	h.begin_stroke({}, w)
	h.dab(w, brush)
	end_stroke()
	await step(300)
	check(wk.ops("delta").size() == sent_n, "no more requests while the game says it is off")
	stub.responder = func(cmd: String) -> Dictionary:
		return {"ok": true, "ms": 1.0}
	lt.set_enabled(false)
	lt.set_enabled(true)
	await step(150)

	print("  the game reports its switches (`gates` of its pose events): off = not live at once, no refusal needed; on again = what differs is sent")
	var gate_keys := ["live_terrain.enabled", "live_terrain.apply", "live_roads.enabled"]
	var seen := [0]
	ctx.link.gates_changed.connect(func() -> void: seen[0] += 1)
	ctx.link._on_event({"ev": "pose", "gates": {"live_terrain.enabled": true, "live_terrain.apply": true, "live_roads.enabled": false}})
	check(seen[0] == 1 and not lt.switched_off() and lt.state() != "unavailable", "a switch of another feature changes nothing here")
	ctx.link._on_event({"ev": "pose", "gates": {"live_terrain.enabled": true, "live_terrain.apply": false, "live_roads.enabled": true}})
	check(lt.switched_off() and lt.state() == "unavailable" and lt.chip_text() == "Live terrain: not live (switched off in the game)" and lt.reason() == "[live_terrain] apply=0 in jc3mod.ini (a kill switch)",
		"live_terrain.apply off: not live at once: " + lt.chip_text() + " / " + lt.reason())
	sent_n = wk.ops("delta").size()
	var applies_n := stub.count("lt apply ")
	h.begin_stroke({}, w)
	h.dab(w, brush)
	end_stroke()
	await step(300)
	check(wk.ops("delta").size() == sent_n and stub.count("lt apply ") == applies_n, "nothing is sent while it is off: no request to the worker, no `lt apply` to be refused")
	ctx.link._on_event({"ev": "pose", "gates": {"live_terrain.enabled": true, "live_terrain.apply": true, "live_roads.enabled": true}})
	check(not lt.switched_off(), "on again")
	await step(300)
	check(await until(func() -> bool: return wk.ops("delta").size() > sent_n and lt.state() == "applied"), "the stroke made meanwhile is sent by itself (a new session sends what differs): " + lt.chip_text())
	ctx.link.gates = {}

	print("  a mod older than this editor (no `lt` command): the ONE message of the live link, not Live terrain advice")
	lt.set_enabled(false)  # (off and on: a new session forgets the refusal above)
	lt.set_enabled(true)
	stub.responder = func(cmd: String) -> Dictionary:
		if cmd.begins_with("lt apply "):
			return {"ok": false, "error": "unknown command: lt"}
		return {"ok": true}
	var said_n := said.size()
	h.begin_stroke({}, w)
	h.dab(w, brush)
	end_stroke()
	await step(120)
	check(await until(func() -> bool: return lt.state() == "unavailable"), "an unknown command switches live off")
	check(lt.hook_old() and lt.why == GameLink.OLD_MOD and lt.chip_tooltip().begins_with(GameLink.OLD_MOD + ".") and said.size() == said_n and not ("apply=1" in lt.chip_tooltip()),
		"the one old-mod message, no `apply=1` advice, no Live terrain message: " + lt.chip_tooltip().replace("\n", " / "))
	stub.responder = func(cmd: String) -> Dictionary:
		return {"ok": true, "ms": 1.0}
	lt.set_enabled(false)
	lt.set_enabled(true)
	check(not lt.hook_old() and lt.why == "", "a new session asks the game again")
	await step(150)
	await until(func() -> bool: return lt.state() in ["applied", "ready"])
	sent_n = wk.ops("delta").size()  # (the strokes above were sent: the next block counts from here)

	print("  Live off / on")
	lt.set_enabled(false)
	check(lt.state() == "off" and lt.chip_text() == "Live terrain: off", "Live off: chip off")
	h.begin_stroke({}, w)
	h.dab(w + Vector2(60, 0), brush)
	end_stroke()
	await step(300)
	check(wk.ops("delta").size() == sent_n, "nothing is sent while Live is off")
	lt.set_enabled(true)
	check(wk.ops("reset").size() >= 1 and bool(wk.ops("reset")[wk.ops("reset").size() - 1].get("tiles", false)), "switching on tells the worker to forget its tiles")
	await step(150)
	check(await until(func() -> bool: return lt.state() == "applied" and wk.ops("delta").size() > sent_n), "switching on sends the tiles that differ from the baseline")

	print("  undo")
	var n_apply := stub.count("lt apply ")
	h.store.set_raw(Vector2i(0, 0), null)  # what Undo of the first stroke does: the tile goes back
	await step(120)
	check(await until(func() -> bool: return stub.count("lt apply ") == n_apply + 1), "undo (set_raw) reaches the game too")
	var last_req: Dictionary = wk.ops("delta")[wk.ops("delta").size() - 1]
	check((last_req["tiles"][0]["cur"] as PackedFloat32Array).count(0.0) == TileStore.N, "the tile sent is all zeros")

	print("  undo / redo of a stroke reach the game")
	var stroke_cmd: Command
	h.begin_stroke({}, w + Vector2(0, 100))
	h.dab(w + Vector2(0, 100), brush)
	stroke_cmd = h.end_stroke()
	ctx.doc.execute(stroke_cmd)
	await step(120)
	await until(func() -> bool: return lt.state() == "applied")
	var a0 := stub.count("lt apply ")
	var d0 := wk.ops("delta").size()
	ctx.doc.undo(ctx.doc.scope_of("ent_island"))
	await step(120)
	check(await until(func() -> bool: return wk.ops("delta").size() == d0 + 1 and stub.count("lt apply ") == a0 + 1), "Ctrl+Z of a stroke goes to the game")
	ctx.doc.redo(ctx.doc.scope_of("ent_island"))
	await step(120)
	check(await until(func() -> bool: return wk.ops("delta").size() == d0 + 2 and stub.count("lt apply ") == a0 + 2), "Ctrl+Y goes to the game")

	print("  Play moves the baseline")
	h.begin_stroke({}, w)
	h.dab(w, brush)
	end_stroke()
	await step(120)
	await until(func() -> bool: return lt.state() == "applied")
	var cur_now: PackedFloat32Array = (h.store.get_tile(Vector2i(0, 0)) as PackedFloat32Array).duplicate()
	lt.after_sync()
	check(not lt.settle_pending and lt.state() == "ready", "after_sync: settle hint gone, chip ready")
	check(wk.ops("reset").size() >= 2, "after_sync: worker forgets its tiles")
	h.begin_stroke({}, w)
	h.dab(w + Vector2(100, 0), brush)
	end_stroke()
	await step(120)
	var req2: Dictionary = wk.ops("delta")[wk.ops("delta").size() - 1]
	check((req2["tiles"][0]["base"] as PackedFloat32Array) == cur_now, "the baseline is the sculpt at the last build; the worker subtracts it")
	await until(func() -> bool: return lt.state() == "applied")

	print("  not live")
	lt.installed = func() -> bool: return false
	h.begin_stroke({}, w)
	h.dab(w, brush)
	end_stroke()
	await step(120)
	check(lt.state() == "unavailable" and "not installed" in lt.chip_tooltip(), "project not installed: not live, the tooltip says why")
	lt.installed = Callable()
	var far := origin + Vector2(1024 + 256, 256)  # tile (2, 0): no built patch
	h.begin_stroke({}, far)
	h.dab(far, brush)
	end_stroke()
	await step(120)
	check(lt.state() == "unavailable" and "no built terrain patch for tile 10, 40" in lt.chip_tooltip(), "a tile without a built patch: not live")
	h.begin_stroke({}, w)
	h.dab(w, brush)
	end_stroke()
	await step(120)
	await until(func() -> bool: return lt.state() == "applied")
	check(lt.state() == "applied" and lt.why == "", "and the next edit on a built tile is live again")

	print("  warm-up (WL)")
	var wr := WorldBounds.of_doc(ctx.doc).rect
	lt.warmed.clear()
	check(lt.warm_target(origin + Vector2(100, 100), wr) == Vector2i(8, 40), "warm: the built patch under the player first")
	lt.warmed[Vector2i(8, 40)] = true
	var nxt := lt.warm_target(origin + Vector2(100, 500), wr)
	check(nxt == Vector2i(8, 41), "then the nearest built neighbour (%s)" % str(nxt))
	lt.warmed[Vector2i(8, 41)] = true
	lt.warmed[Vector2i(9, 40)] = true
	check(lt.warm_target(origin + Vector2(100, 100), wr) == Vector2i(-1, -1), "only built patches: nothing left to warm")
	lt.warmed.clear()
	var n_warm := wk.ops("warm").size()
	ctx.link.has_player = true
	ctx.link.player = Vector3(origin.x + 100, 300, origin.y + 100)
	await step(60)
	var warms := wk.ops("warm")
	check(warms.size() > n_warm and (warms[n_warm]["patches"] as Array)[0] == [8, 40], "an idle tick asks the worker to prepare the player's patch first: %s" % str(warms.slice(n_warm)))
	check(warms.size() - n_warm <= 3, "and never more than the built patches round it (%d requests)" % (warms.size() - n_warm))
	lt.after_sync()
	check(lt.warmed.is_empty(), "after a sync the patches are prepared again (the files changed)")
	ctx.link.has_player = false

	await test_sculpt_region(outd, w, brush)
	await test_bake()

	print("  link lost")
	ctx.link.disconnect_link()
	check(lt.state() == "no_game", "link down: no game")
	check(changed_n[0] > 10, "the chip was told of every change (%d)" % changed_n[0])
	lt.queue_free()
	await process_frame
	check(wk.stopped, "leaving the tree stops the worker")


## s3d-live-terrain: a patch the game's 3D sculpt shows gets its heights as the sculpt kernel's ground (`s3d ground_region`, before the payloads),
## not as the file's arrays; the game's reply names the held patches, the worker is told; a refusal leaves the payloads path as it was.
func test_sculpt_region(outd: String, w: Vector2, brush: Brush) -> void:
	print("  3D sculpt: live heights as the kernel's ground region (s3d-live-terrain)")
	var rdir := outd.path_join("with space")
	DirAccess.make_dir_recursive_absolute(rdir)
	var region := func(n: int) -> Dictionary:
		var path := rdir.path_join("s3dg_%d.f32" % n)
		var f := FileAccess.open(path, FileAccess.WRITE)
		f.store_buffer(PackedFloat32Array([1.0, 2.0, 3.0, 4.0]).to_byte_array())
		f.close()
		return {"path": path, "cols": 2, "rows": 2, "x0": -12288.0, "z0": 4096.0, "step": 2.0, "key": "10677940297100258556"}
	var old_wk: Callable = wk.responder
	var n_reg := [0]
	wk.responder = func(req: Dictionary) -> Dictionary:
		if req["op"] == "s3d_ground":
			n_reg[0] += 1
			return {"ok": true, "ground": req["ground"] != null, "held": 0, "s3d_regions": [region.call(n_reg[0])] if req["ground"] != null else []}
		var r: Dictionary = old_wk.call(req)
		if req["op"] == "delta" and lt.sculpt_ground.size() > 0:
			n_reg[0] += 1
			r["s3d_regions"] = [region.call(n_reg[0])]
		return r
	var refuse := [false]
	stub.responder = func(cmd: String) -> Dictionary:
		if cmd.begins_with("lt apply "):
			return {"ok": true, "applied": ["positions"], "ms": 1.7}
		if cmd.begins_with("s3d ground_region "):
			if refuse[0]:
				return {"ok": false, "error": "unknown command: s3d ground_region"}
			return {"ok": true, "changed": [-12288.0, 4096.0, -12286.0, 4098.0], "stale": true, "replayed": true, "meshed": [[8, 40]], "held": [[8, 40]], "ms": 3.5}
		return {"ok": true}
	var g := {"path": rdir.path_join("ground.raw"), "cols": 2049, "rows": 2049, "x0": -12288.0, "z0": 4096.0, "step": 2.0, "north_up": 0}
	lt.set_sculpt_ground(g)
	var sg := wk.ops("s3d_ground")
	check(sg.size() >= 1 and sg[-1]["ground"] == g and str(sg[-1]["out"]) == outd, "the kernel's base ground goes to the worker with the payload folder")
	check(await until(func() -> bool: return stub.count("s3d ground_region ") == 1), "the worker's region of the stored live heights goes to the game at once")
	var line: String = stub.lines.filter(func(l: String) -> bool: return l.begins_with("s3d ground_region "))[0]
	var rpath := line.substr("s3d ground_region ".length()).split(".f32")[0] + ".f32"
	check(rpath.begins_with(rdir) and line.ends_with(".f32 2 2 -12288.0 4096.0 2.0 10677940297100258556"), "the line: path (with a space) COLS ROWS X0 Z0 STEP KEY (the u64 key as given): " + line)
	check(not FileAccess.file_exists(rpath), "the region file is removed once the game read it")
	check(await until(func() -> bool: return wk.ops("s3d_held").size() >= 1 and wk.ops("s3d_held")[-1]["held"] == [[8, 40]]), "the game's held patches go to the worker")
	check(lt.sculpt_held.has(Vector2i(8, 40)) and wk.reqs.any(func(r: Dictionary) -> bool: return r["op"] == "ack" and int(r.get("x", -1)) == 8 and int(r.get("z", -1)) == 40 and not bool(r.get("ok", true))),
		"patch (8, 40) is held: the worker is told the game holds the file's arrays there (ack false)")

	var corner := origin + Vector2(500, 256)  # tiles (0, 0) and (1, 0): patches (8, 40) and (9, 40)
	var n0 := stub.lines.size()
	h.begin_stroke({}, corner)
	h.dab(corner, brush)
	end_stroke()
	await step(120)
	check(await until(func() -> bool: return lt.state() == "applied" and not lt.is_busy()), "a stroke over the held patch and its neighbour: applied")
	var after := stub.lines.slice(n0)
	var ri := -1
	var applies: Array = []
	for i in after.size():
		if (after[i] as String).begins_with("s3d ground_region ") and ri < 0:
			ri = i
		if (after[i] as String).begins_with("lt apply "):
			applies.append([i, after[i]])
	check(ri >= 0 and applies.size() >= 1 and int(applies[0][0]) > ri, "the region goes before the payloads: %s" % str(after))
	check(not applies.any(func(a: Array) -> bool: return "_08_40_" in str(a[1])) and applies.any(func(a: Array) -> bool: return "_09_40_" in str(a[1])),
		"no `lt apply` for the held patch (8, 40), the plain patch (9, 40) goes as before")
	check(lt.last.get("patches", 0) >= 2 and lt.last.get("refused", []).is_empty(), "both count as applied (the held one through the sculpt), nothing refused: %s" % str(lt.last))
	check(lt.settle_pending, "the settle is pending (the files need the change)")

	print("  3D sculpt: a game that refuses `s3d ground_region` keeps the payload path")
	refuse[0] = true
	lt.sculpt_held.clear()
	n0 = stub.lines.size()
	h.begin_stroke({}, corner)
	h.dab(corner + Vector2(2, 0), brush)
	end_stroke()
	await step(120)
	check(await until(func() -> bool: return lt.state() == "applied" and not lt.is_busy()), "applied")
	check(lt.region_off != "" and stub.lines.slice(n0).filter(func(l: String) -> bool: return l.begins_with("lt apply ")).size() == 2, "refused once: off for the session, both payloads sent (%s)" % lt.region_off)
	var nr := stub.count("s3d ground_region ")
	h.begin_stroke({}, corner)
	h.dab(corner + Vector2(4, 0), brush)
	end_stroke()
	await step(120)
	await until(func() -> bool: return lt.state() == "applied" and not lt.is_busy())
	check(stub.count("s3d ground_region ") == nr, "no further region while it is off")
	lt.set_sculpt_ground(g)
	check(lt.region_off == "", "a new ground (the next preview) tries again")
	refuse[0] = false
	await until(func() -> bool: return not lt.is_busy())

	lt.after_sync()
	check(lt.sculpt_ground.is_empty() and wk.ops("s3d_ground")[-1]["ground"] == null, "after a sync the worker writes no region until the game has the new build's ground")
	wk.responder = old_wk


## The finished patches (core/live_bake.gd): after a stroke the bake process's patches go into the game, the live worker goes on from them, the settle waits
## for them, and its plan leaves them alone.
func test_bake() -> void:
	print("Finished patches (LiveBake)")
	var outd := _tmp().path_join("out")
	var bk := LiveBake.new()
	bk.set_process(false)
	root.add_child(bk)
	bk.setup(lt)
	var bw := StubWorker.new()
	bk.worker = bw
	var logs := [0]
	bk.log_file = func(_layer: String) -> String:
		logs[0] += 1
		return ""
	var baked: Array = []  # what the game holds: [lod, x, z, sha1]
	var live: Array = []
	var skip: Array = []
	var sun: Array = []  # the terrain shadow maps it holds ([] = an older mod does not say)
	var loaded := [false]  # a mod that names the patches it has loaded
	var put: Array = []  # the bake process's slices of the new build
	var old_wk := wk.responder
	var id := [0]
	wk.responder = func(req: Dictionary) -> Dictionary:
		if req["op"] == "bake_inputs":
			id[0] += 1
			return {"ok": true, "inputs": {"id": id[0], "hash": "h", "dir": "BUILD", "boxes": [], "all": [], "keys": "k.json"}, "roads": "OUT/roads.jsonl", "settle": null}
		return old_wk.call(req)
	stub.responder = func(cmd: String) -> Dictionary:
		if cmd == "lt loaded":
			return {"ok": true, "patches": [[9, 8, 40], [9, 3, 3], [9, 4, 3]]} if loaded[0] else {"ok": false, "error": "usage: lt list"}
		if cmd == "s3d bake list":
			return {"ok": true, "baked": baked.duplicate(), "live": live.duplicate(), "seq": 41, "horizon": sun.duplicate()}
		if cmd.begins_with("s3d bake ") and cmd != "s3d bake clear":
			return {"ok": true, "state": "done", "skipped": skip.duplicate()}
		if cmd.begins_with("lt apply "):
			return {"ok": true, "applied": ["positions"], "ms": 1.7}
		return {"ok": true}
	var sea := ["w1", ""]  # the id of the wave maps of the live ground, why there are none
	var slices := [[[9, 8, 40, "aa"], [9, 9, 40, "bb"]], [[10, 4, 20, "cc"]]]
	var at := [0]
	bw.responder = func(req: Dictionary) -> Dictionary:
		if req["op"] == "held":
			return {"ok": true, "live": {"terrain/jc3/patches/patch_09_08_40.streampatch": "aa"}, "slices": put.duplicate(true)}
		if req["op"] == "water":
			return {"ok": true, "dir": "OUT/water_%s" % sea[0] if str(req["shown"]) != sea[0] else null, "id": sea[0], "why": sea[1]}
		if req["op"] == "horizon":
			var now := "h%s" % "_".join((req["slices"] as Array).map(func(k: int) -> String: return str(k)))
			return {"ok": true, "dir": "OUT/%s" % now if str(req["shown"]) != now else null, "id": now, "why": ""}
		if req["op"] != "bake":
			return {"ok": true}
		var ps: Array = slices[at[0]] if at[0] < slices.size() else []
		at[0] += 1
		var path := outd.path_join("bake_%d.bin" % at[0])
		var f := FileAccess.open(path, FileAccess.WRITE)
		f.store_string("LTB1")
		f.close()
		var veg = null
		if at[0] == 2:
			veg = outd.path_join("veg 2.json")
			FileAccess.open(veg, FileAccess.WRITE).close()
		return {"ok": true, "container": path if not ps.is_empty() else null, "veg": veg, "left": maxi(0, slices.size() - at[0]), "refused": [],
			"patches": ps.map(func(p: Array) -> Dictionary: return {"lod": p[0], "x": p[1], "z": p[2], "sha1": p[3], "inputs": "i", "path": "%s.streampatch" % p[3]})}
	var pump := func(cond: Callable) -> bool:
		var t0 := Time.get_ticks_msec()
		while Time.get_ticks_msec() - t0 < 5000:
			stub.pump()
			ctx.link.poll()
			lt.tick(now_ms)
			bk.tick(now_ms)
			if cond.call():
				return true
			await process_frame
		return false
	var brush := Brush.new()
	brush.radius = 32.0
	brush.strength = 1.0
	var w := origin + Vector2(256, 256)
	await pump.call(func() -> bool: return not lt.is_busy())
	now_ms += 1000
	var stroke := func() -> void:
		h.begin_stroke({}, w)
		h.dab(w, brush)
		end_stroke()
		now_ms += 120
	await stroke.call()
	check(await pump.call(func() -> bool: return lt.state() == "applied" and not lt.is_busy()), "the quick round first")
	check(bw.ops("bake").is_empty() and bk.busy(), "inside the pause nothing is made yet, but it is wanted (the settle waits)")
	var n0 := stub.lines.size()
	now_ms += LiveBake.IDLE_MS
	check(await pump.call(func() -> bool: return not bk.busy()), "the edits paused: the finished patches are made")
	var sent := stub.lines.slice(n0).filter(func(l: String) -> bool: return l.begins_with("s3d bake"))
	check(sent.size() == 3 and sent[0] == "s3d bake list" and sent[1] == "s3d bake seq=41 " + outd.path_join("bake_1.bin") and sent[2] == "s3d bake seq=41 %s veg=%s" % [outd.path_join("bake_2.bin"), outd.path_join("veg 2.json")],
		"the game is asked what it shows, then gets each slice with the number of its last edit: %s" % str(sent))
	check(logs[0] == 1 and wk.ops("bake_inputs").size() == 1 and str(wk.ops("bake_inputs")[0]["layer"]) == "ent_island", "the live worker hands over the live state once per cycle")
	check(bw.ops("bake").size() == 2 and (bw.ops("bake")[1]["shown"] as Array).size() == 2, "the second slice knows what the game took: %s" % str(bw.ops("bake")[1]["shown"]).left(200))
	check(wk.ops("baked").size() == 2 and int(wk.ops("baked")[0]["id"]) == 1 and (wk.ops("baked")[0]["patches"] as Array).size() == 2, "the quick rounds go on from the finished patches")
	check(stub.lines.slice(n0).count("world water OUT/water_w1") == 1 and bk.maps.get("water") == "w1", "the sea gets the wave maps of the new ground: %s" % str(stub.lines.slice(n0)).left(300))
	check(bk.entries.size() == 3 and bk.swapped == 3 and not FileAccess.file_exists(outd.path_join("bake_1.bin")), "three finished patches, the files are removed")

	print("  an edit made meanwhile")
	baked.assign([[9, 8, 40, "aa"], [9, 9, 40, "bb"], [10, 4, 20, "cc"]])
	slices.assign([[[9, 8, 40, "dd"], [9, 9, 40, "ee"]], [[10, 4, 20, "ff"]]])
	at[0] = 0
	skip.append([9, 8, 40])
	await stroke.call()
	await pump.call(func() -> bool: return lt.state() == "applied" and not lt.is_busy())
	now_ms += LiveBake.IDLE_MS
	await pump.call(func() -> bool: return at[0] == 1 and wk.ops("baked").size() == 3)
	check((wk.ops("baked")[2]["patches"] as Array).size() == 1 and str(bk.entries[Vector3i(9, 8, 40)]["sha1"]) == "aa" and str(bk.entries[Vector3i(9, 9, 40)]["sha1"]) == "ee",
		"a patch the game skips (edited since) is not taken for finished")
	check(bk.busy(), "...and another cycle is wanted for it")
	skip.clear()
	baked.assign([[9, 9, 40, "ee"], [10, 4, 20, "cc"]])
	now_ms += LiveBake.IDLE_MS
	check(await pump.call(func() -> bool: return not bk.busy()), "the next cycle takes the rest")
	check((bw.ops("bake")[-1]["shown"] as Array).size() == 2, "only patches the game still shows as this editor's count: %s" % str(bw.ops("bake")[-1]["shown"]).left(200))

	check(stub.lines.count("world water OUT/water_w1") == 1, "the same waves are not sent again")

	print("  waves")
	var waves := func() -> Array:
		n0 = stub.lines.size()
		at[0] = slices.size()
		bk.want()
		now_ms += LiveBake.IDLE_MS
		await pump.call(func() -> bool: return not bk.busy())
		return stub.lines.slice(n0).filter(func(l: String) -> bool: return l.begins_with("world water"))
	print("  the roads' ground in the game's own sculpt")
	var paths: Array = []
	var meshed := [false]
	bk.show_roads = func(path: String, then: Callable) -> void:
		paths.append(path)
		then.call(meshed[0])
	var lists := stub.lines.count("s3d bake list")
	await waves.call()
	check(paths == ["OUT/roads.jsonl"] and stub.lines.count("s3d bake list") == lists + 1, "each cycle hands them over; the game has them: on it goes")
	meshed[0] = true
	await waves.call()
	check(paths.size() == 2 and stub.lines.count("s3d bake list") == lists + 3, "the game made patches for them: what it shows is asked again, so this cycle finishes those too")
	bk.show_roads = Callable()

	sea[0] = "w2"
	check(await waves.call() == ["world water OUT/water_w2"], "an edit that changes them sends them")
	sea.assign(["", "the installed build has no water_mod.ddsc"])
	check(await waves.call() == [] and bw.ops("bake").size() > 0, "a build without wave maps: they wait for the build")
	var asks := bw.ops("water").size()
	await waves.call()
	check(bw.ops("water").size() == asks, "...and are not asked for again")
	sea.assign(["w3", ""])

	print("  terrain shadow maps")
	var shade := func() -> Array:
		n0 = stub.lines.size()
		await waves.call()
		return stub.lines.slice(n0).filter(func(l: String) -> bool: return l.begins_with("world horizon"))
	check(bw.ops("horizon").is_empty(), "a mod that does not say which ones it holds: none are made")
	sun.assign([7, 8])
	check(await shade.call() == ["world horizon OUT/h7_8"] and (bw.ops("horizon")[-1]["slices"] as Array) == [7, 8], "the two the game holds are made and sent, though the waves wait for the build")
	check(await shade.call() == [] and bk.maps.get("horizon") == "h7_8", "the same ones are not sent again")
	sun.assign([8, 9])
	check(await shade.call() == ["world horizon OUT/h8_9"], "the clock moved on: the new ones")

	print("  the settle")
	var asked := [0]
	bk.ask_held("BUILD", func() -> void: asked[0] += 1)
	await pump.call(func() -> bool: return asked[0] == 1)
	var args := bk.plan_args(_tmp().path_join("held_build"))
	check(asked[0] == 1 and args.size() == 2 and args[0] == "--live-files" and FileAccess.get_file_as_string(args[1]).contains("patch_09_08_40"), "the plan learns which new files the game shows already: %s" % str(args))
	check(not (bw.ops("held")[-1] as Dictionary).has("loaded"), "a mod that does not say what it has loaded: the rest reloads")
	loaded[0] = true
	for i in 2:
		put.append({"container": outd.path_join("new_%d.bin" % i), "veg": null, "patches": [{"lod": 9, "x": 3 + i, "z": 3, "sha1": "n%d" % i, "inputs": "",
			"path": "B/%d.streampatch" % i, "file": "terrain/jc3/patches/patch_09_%02d_03.streampatch" % (3 + i)}]})
	skip.assign([[9, 4, 3]])
	n0 = stub.lines.size()
	var first := [-1, Callable()]
	bk.before_new = func(go: Callable) -> void: first.assign([stub.lines.slice(n0).filter(func(l: String) -> bool: return "new_" in l).size(), go])
	bk.ask_held("BUILD", func() -> void: asked[0] += 10)
	await pump.call(func() -> bool: return first[0] >= 0)
	for i in 5:
		await pump.call(func() -> bool: return true)
	check(first[0] == 0 and asked[0] == 1 and stub.lines.slice(n0).filter(func(l: String) -> bool: return "new_" in l).is_empty(), "what must leave the game before the new ground leaves first, and the ground waits for it")
	bk.before_new = Callable()
	n0 = stub.lines.size()
	bk.ask_held("BUILD", func() -> void: asked[0] += 1)
	await pump.call(func() -> bool: return asked[0] == 2)
	skip.clear()
	args = bk.plan_args(_tmp().path_join("held_build"))
	var said := FileAccess.get_file_as_string(args[1])
	check((bw.ops("held")[-1]["loaded"] as Array).size() == 3 and stub.lines.slice(n0).filter(func(l: String) -> bool: return "new_" in l).size() == 2, "the build's other new patches go in before the sync: %s" % str(stub.lines.slice(n0)))
	check("patch_09_08_40" in said and "patch_09_03_03" in said and not "patch_09_04_03" in said, "...and are held too, but for one the game did not take: %s" % said)
	put.clear()
	loaded[0] = false
	var rel := [false]
	bk.release(func(ok: bool, _why := "") -> void: rel[0] = ok)
	await pump.call(func() -> bool: return rel[0])
	check(rel[0] and bw.ops("release").size() == 1, "a build waits until the process let go of its files")
	lt.begin_settle()
	bk.want()
	now_ms += 1000
	var n_bakes := bw.ops("bake").size()
	for i in 5:
		await pump.call(func() -> bool: return true)
	check(bw.ops("bake").size() == n_bakes and not bk.busy(), "while a build runs nothing is made")
	n0 = stub.lines.size()
	lt.end_settle(true)
	await pump.call(func() -> bool: return stub.lines.slice(n0).has("s3d bake clear"))
	check(stub.lines.slice(n0).has("s3d bake clear") and bk.entries.is_empty() and bk.plan_args("x").is_empty(), "after the sync the files are the baseline: the game forgets its kept finished patches")

	check(not bk.maps.has("water"), "what waves the game shows is not known after a build: the next edit sends them")
	check(await waves.call() == ["world water OUT/water_w3"], "...so they are right again whatever the build brought")

	print("  refusals, an old mod")
	var got: Array = []
	bk.refused.connect(func(p: Array) -> void: got.append_array(p))
	now_ms += 1000
	await pump.call(func() -> bool: return not bk.busy() and not lt.is_busy())
	bw.responder = func(_req: Dictionary) -> Dictionary:
		return {"ok": true, "container": null, "veg": null, "left": 0, "patches": [], "refused": [{"lod": 9, "x": 8, "z": 40, "box": [0, 0, 512, 512], "why": "quads after coarsening"}]}
	bk.want()
	now_ms += LiveBake.IDLE_MS
	await pump.call(func() -> bool: return not bk.busy())
	check(got.size() == 1, "a shape the writer refuses is reported")
	stub.responder = func(cmd: String) -> Dictionary:
		if cmd.begins_with("s3d bake"):
			return {"ok": false, "error": "unknown command"}
		return {"ok": true, "applied": ["positions"], "ms": 1.0} if cmd.begins_with("lt apply ") else {"ok": true}
	n0 = stub.lines.size()
	for i in 2:
		await stroke.call()
		await pump.call(func() -> bool: return lt.state() == "applied" and not lt.is_busy())
		now_ms += LiveBake.IDLE_MS
		await pump.call(func() -> bool: return not bk.busy())
	check(stub.lines.slice(n0).count("s3d bake list") == 1 and not bk.busy(), "a mod without finished patches is asked once: the quick rounds and the settle as before")
	lt.bake = null
	bk.queue_free()
	wk.responder = old_wk


func end_stroke() -> void:
	h.end_stroke()


func _payload(px: int, pz: int, dir: String) -> Dictionary:
	var path := dir.path_join("ltp1_09_%02d_%02d_%d.bin" % [px, pz, lt._stroke])
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string("LTP1")
	f.close()
	return {"x": px, "z": pz, "path": path, "ms": 100.0}


func test_worker_process() -> void:
	print("LT-4: the real worker process (tools/re/lt_live.py serve)")
	var w := LiveTerrainWorker.new()
	var empty := _tmp().path_join("worker_root")
	DirAccess.make_dir_recursive_absolute(empty)
	w.roots = [empty]
	var got: Array = []
	w.request({"op": "info"}, func(r: Dictionary) -> void: got.append(r))
	var zero := PackedFloat32Array()
	zero.resize(TileStore.N)
	var bump := zero.duplicate()
	bump[1000] = 3.0
	w.request({"op": "delta", "stroke": 1, "out": _tmp().path_join("worker_out"), "mode": "set", "tiles": [{"x": 8, "z": 40, "cur": bump, "base": bump}]},
		func(r: Dictionary) -> void: got.append(r))
	var t0 := Time.get_ticks_msec()
	var idle := 0
	while got.size() < 2 and Time.get_ticks_msec() - t0 < 30000:
		w.poll()
		idle += 1 if got.size() < 2 and not w.busy() else 0
		await process_frame
	check(got.size() == 2, "the thread answered both requests without blocking this one")
	check(idle == 0 and not w.busy(), "busy until the last answer, also while the process has the request (%d frames said idle)" % idle)
	if got.size() == 2:
		check(got[0].get("ok", false) and got[0]["roots"] == [empty] and w.starts == 1, "info: the process started once, with our --root")
		check(got[1].get("ok", false) and (got[1]["patches"] as Array).is_empty(), "cur == base: a zero delta, nothing to send: %s" % str(got[1]).left(120))
	var wired := LiveTerrainWorker.wire({"op": "delta", "tiles": [{"x": 1, "z": 2, "cur": bump, "base": zero}]})
	var t: Dictionary = wired["tiles"][0]
	check(Marshalls.base64_to_raw(t["b64"]).to_float32_array() == bump and Marshalls.base64_to_raw(t["base_b64"]).to_float32_array() == zero, "wire: tiles travel as base64 float32, cur and base")
	check(not LiveTerrainWorker.wire({"op": "delta", "tiles": [{"x": 1, "z": 2, "cur": bump, "base": null}]})["tiles"][0].has("base_b64"), "wire: no base, no base_b64")
	w.stop()
	check(not w.busy(), "stopped")
