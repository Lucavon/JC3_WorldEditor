extends SceneTree
## DV tests: "Drive here" (ui/game_drive.gd + the game bar button in ui/game_overlay.gd) against a stub link in GDScript, and the
## Models search hint for vehicles. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_dv_tests.gd
## Exit code 0 = all passed. Writes only build/dv_test/. Never touches the game or the real link file.

const TOKEN := "dvtok"

var fails := 0
var checks := 0
var server := TCPServer.new()
var peers: Array = []
var log: PackedStringArray = PackedStringArray()
var ray_after := 0  ## the stub game's terrain collision "streams in": this many `ground` polls answer ghf first
var ground_polls := 0
var ground_y := 1040.0
var skew := 0  ## ms added to the real clock: tests jump over the landing's poll interval


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	server.listen(0, "127.0.0.1")
	test_pure()
	await test_landing()
	await test_drive()
	await test_play()
	await test_bar()
	test_vehicle_hint()
	EditorTeardown.run()
	print("%d checks, %d failed" % [checks, fails])
	quit(1 if fails > 0 else 0)


# --- stub game ----------------------------------------------------------------------------------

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
			var reply := {"ok": true, "proto": 1, "pid": 4242}
			if p["hello"]:
				var id := int(line.substr(1, line.find(" ") - 1))
				var body := line.substr(line.find(" ") + 1)
				log.append(body)
				reply = {"ok": true, "id": id}
				if body.begins_with("ground "):
					ground_polls += 1
					var npts := (body.split(" ").size() - 1) / 2
					var pts: Array = []
					for i in npts:
						pts.append({"y": ground_y, "src": "ray" if ground_polls > ray_after else "ghf"})
					reply["points"] = pts
			p["hello"] = true
			peer.put_data((JSON.stringify(reply) + "\n").to_utf8_buffer())


func pose(player: Vector3, world: bool = true) -> void:
	for p in peers:
		if p["hello"]:
			(p["peer"] as StreamPeerTCP).put_data((JSON.stringify({"ev": "pose", "world": world, "player": true,
				"pos": [player.x, player.y, player.z], "camera": {"mode": "game", "pos": [0, 0, 0], "yaw": 0}}) + "\n").to_utf8_buffer())


func until(cond: Callable, link: GameLink, ms: int = 4000) -> bool:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		pump()
		link.poll()
		if cond.call():
			return true
		await process_frame
	return false


## Pumps the stub and the link, jumping the clock 150 ms every 10 real ms (so a 500 ms poll interval costs ~35 ms), until cond.
func until_fast(cond: Callable, link: GameLink, landers: Array = [], ms: int = 4000) -> bool:
	var t0 := Time.get_ticks_msec()
	var tick := t0
	while Time.get_ticks_msec() - t0 < ms:
		pump()
		link.poll()
		if Time.get_ticks_msec() - tick >= 10:
			tick = Time.get_ticks_msec()
			skew += 150
		for l: PlayLanding in landers:
			l.poll(link.now_ms())
		if cond.call():
			return true
		await process_frame
	return false


func index_of(prefix: String) -> int:
	for i in log.size():
		if log[i].begins_with(prefix):
			return i
	return -1


func last(prefix: String) -> String:
	for i in range(log.size() - 1, -1, -1):
		if log[i].begins_with(prefix):
			return log[i]
	return ""


func make_doc() -> Document:
	var d := Document.new()
	d.load_entity("layer", "L", "", {"name": "Island", "kind": "island", "origin": [1000.0, 2000.0]})
	d.load_entity("road", "ent_road", "L", {"name": "road_1", "pos": [0.0, 0.0, 0.0], "closed": false,
		"points": [[0.0, 1030.0, 0.0], [100.0, 1034.0, 0.0], [100.0, 1034.0, -100.0]]})
	d.load_entity("prop", "ent_box", "L", {"name": "box", "pos": [50.0, 0.0, 50.0], "yaw": 90.0, "asset": "models/x.lod"})
	d.dirty = false
	return d


func make_link() -> GameLink:
	var dir := BuildRunner.workspace().path_join("build/dv_test")
	DirAccess.make_dir_recursive_absolute(dir)
	var f := FileAccess.open(dir.path_join("jc3mod_link.json"), FileAccess.WRITE)
	f.store_string(JSON.stringify({"proto": 1, "port": server.get_local_port(), "token": TOKEN, "pid": 4242}))
	f.close()
	var link := GameLink.new()
	link.link_file = dir.path_join("jc3mod_link.json")
	link.retry_ms = 60
	link.clock = func() -> int: return Time.get_ticks_msec() + skew
	return link


# --- tests --------------------------------------------------------------------------------------

func test_pure() -> void:
	print("where the car goes (pure)")
	check(GameDrive.heading_of(Vector2(0, -1)) == 0.0 and GameDrive.heading_of(Vector2(1, 0)) == 90.0 and GameDrive.heading_of(Vector2(0, 1)) == 180.0,
		"heading: north 0, east 90, south 180")
	var d := make_doc()
	var t := GameDrive.target_of(d, "ent_road", Vector2(1040, 2003))
	check((t["pos"] as Vector2).is_equal_approx(Vector2(1040, 2000)) and t["heading"] == 90.0 and absf(float(t["y"]) - 1031.6) < 0.01,
		"on the road where it was clicked: (1040, 2000), heading east, the road's height there (%s)" % str(t))
	t = GameDrive.target_of(d, "ent_road", Vector2(1110, 1950))
	check((t["pos"] as Vector2).is_equal_approx(Vector2(1100, 1950)) and t["heading"] == 0.0, "after the bend: heading north (%s)" % str(t))
	t = GameDrive.target_of(d, "ent_box", Vector2.ZERO)
	check((t["pos"] as Vector2).is_equal_approx(Vector2(1050, 2050)) and t["heading"] == 0.0 and is_nan(float(t["y"])),
		"an object: its place, facing its yaw (90 = north), height from the ground")
	check(GameDrive.target_of(d, "nope", Vector2.ZERO).is_empty(), "no entity: {}")


func reset_stub(after: int, y: float) -> void:
	log.clear()
	ray_after = after
	ground_polls = 0
	ground_y = y


func count(prefix: String) -> int:
	var n := 0
	for l in log:
		if l.begins_with(prefix):
			n += 1
	return n


func test_landing() -> void:
	print("PlayLanding: hold until the terrain collision (`ground` ray) exists, then place")
	var link := make_link()
	await until(func() -> bool: return link.is_connected_to_game(), link)
	pose(Vector3(0, 1100, 0))
	await until(func() -> bool: return link.has_player, link)
	var ld := PlayLanding.new()
	var res: Array = []
	var msgs: Array = []
	ld.message.connect(func(t: String) -> void: msgs.append(t))
	ld.finished.connect(func(r: Dictionary) -> void: res.append(r))
	# the ground is 1180 m; the first three ray polls answer ghf (no collision yet)
	reset_stub(3, 1180.0)
	ld.start(link, Vector2(500, 600), 1150.0, 90.0, "load")
	await until(func() -> bool: return last("tp ") != "", link)
	check(index_of("gravity off") >= 0 and index_of("gravity off") < index_of("tp "), "gravity off first, then the tp")
	check(last("tp ") == "tp 500.00 1190.00 600.00 load 90.0", "held 40 m above the estimate (1150): " + last("tp "))
	ld.poll(link.now_ms())
	check(last("ground ") == "" and ld.active(), "he has not arrived (the pose is elsewhere): the ray is not polled yet")
	pose(Vector3(500, 1190, 600))
	await until(func() -> bool: return link.player.x > 499.0, link)
	check(await until_fast(func() -> bool: return last("tp ").contains(" instant "), link, [ld], 8000), "the placement comes")
	check(ground_polls == 5, "ghf answers are not enough, and two agreeing ray hits are needed: %d polls" % ground_polls)
	check(last("tp ") == "tp 500.00 1181.00 600.00 instant 90.0" and index_of("gravity game") > index_of("tp 500.00 1181.00"),
		"placed 1 m above the ray (1180), then gravity back: " + last("tp "))
	check(res.is_empty(), "not finished before he is seen standing there")
	pose(Vector3(500, 1181, 600))
	check(await until_fast(func() -> bool: return not res.is_empty(), link, [ld]), "finished")
	check(res[0]["ok"] and res[0]["y"] == 1180.0 and res[0]["ground"] == 1180.0 and msgs[-1].contains("stands on the ground"), "ok: " + str(res[0]))
	# two points (Drive here: Rico + the car), sea level is the floor, gravity stays off when the caller says so
	reset_stub(0, 1010.0)
	res.clear()
	ld.start(link, Vector2(500, 600), 1030.0, 0.0, "instant", [Vector2(510, 600)], NAN, false)
	await until_fast(func() -> bool: return last("ground ") != "", link, [ld])
	check(last("ground ") == "ground 500.00 600.00 510.00 600.00", "both points in one ray request: " + last("ground "))
	pose(Vector3(500, 1025, 600))
	check(await until_fast(func() -> bool: return not res.is_empty(), link, [ld]) and res[0]["ok"], "finished")
	check(res[0]["y"] == 1024.0 and res[0]["ys"] == [1024.0, 1024.0] and last("tp ") == "tp 500.00 1025.00 600.00 instant 0.0" and last("gravity") == "gravity off",
		"seabed below sea level: stands on the water; release=false keeps gravity off: " + last("tp ") + " / " + last("gravity"))
	# a road deck above the terrain is a floor
	reset_stub(0, 1000.0)
	res.clear()
	ld.start(link, Vector2(500, 600), 1030.0, 0.0, "instant", [], 1100.0)
	pose(Vector3(500, 1101, 600))
	check(await until_fast(func() -> bool: return not res.is_empty(), link, [ld]) and last("tp ") == "tp 500.00 1101.00 600.00 instant 0.0", "hint above the ray wins: " + last("tp "))
	# he falls anyway: placed again
	reset_stub(0, 1180.0)
	res.clear()
	msgs.clear()
	ld.start(link, Vector2(500, 600), 1150.0, 90.0, "instant")
	pose(Vector3(500, 1100, 600))
	await until_fast(func() -> bool: return count("tp ") >= 3, link, [ld], 8000)
	check(count("tp ") >= 3 and msgs.any(func(m: String) -> bool: return m.contains("placing him again")) and index_of("gravity off") >= 0,
		"below the ground after the release: gravity off and placed again (%d tps)" % count("tp "))
	pose(Vector3(500, 1181, 600))
	check(await until_fast(func() -> bool: return not res.is_empty(), link, [ld], 8000) and res[0]["ok"], "stands now")
	# the collision never comes
	reset_stub(1000000, 1180.0)
	res.clear()
	ld.start(link, Vector2(500, 600), 1150.0, 90.0, "load")
	pose(Vector3(500, 1190, 600))
	await until_fast(func() -> bool: return ground_polls >= 2, link, [ld])
	ld.poll(link.now_ms() + PlayLanding.TIMEOUT_MS + 1)
	check(not res.is_empty() and not res[0]["ok"] and res[0]["held"] and res[0]["error"].contains("did not load within 90 s"), "timeout: held, with a clear message: " + str(res))
	check(msgs[-1].contains("gravity off") and last("gravity") == "gravity off" and count("tp ") == 1, "he stays up there: no placement, no gravity back")
	# cancel
	res.clear()
	ld.start(link, Vector2(500, 600), 1150.0, 90.0, "load")
	ld.cancel()
	check(not ld.active() and not res[0]["ok"] and res[0]["error"].contains("cancelled"), "Cancel stops the wait")
	link.disconnect_link()
	ld.free()


func test_drive() -> void:
	print("Drive here against the stub")
	var ctx := EditorContext.new()
	ctx.doc = make_doc()
	ctx.link = make_link()
	var drv := GameDrive.new()
	drv.setup(ctx)
	var said: Array = []
	drv.message.connect(func(t: String) -> void: said.append(t))
	check(not drv.drive("ent_road", Vector2(1040, 2003)) and said[-1].contains("needs the game"), "offline: says to start the game")
	check(await until(func() -> bool: return ctx.link.is_connected_to_game(), ctx.link), "connected")
	pose(Vector3(1000, 1031, 2100))
	await until(func() -> bool: return ctx.link.world_ready, ctx.link)
	reset_stub(2, 1040.0)  # the ground is 1040 m, its collision answers from the third poll on
	check(drv.drive("ent_road", Vector2(1040, 2003)), "drive on the road")
	await until(func() -> bool: return last("tp ") != "", ctx.link)
	check(last("tp ") == "tp 1040.00 1071.60 1996.00 instant 180.0", "Rico 4 m left of the car (north of an eastbound road), facing it, held 40 m above the road height: %s" % last("tp "))
	check(index_of("gravity off") >= 0 and index_of("gravity off") < index_of("tp "), "gravity off before the tp")
	check(not drv.pending.is_empty() and last("spawn") == "", "the car waits until Rico stands on the ground")
	drv.poll(ctx.link.now_ms())
	check(last("spawn") == "", "Rico not there yet: still waiting")
	pose(Vector3(1040, 1071.6, 1996))
	await until(func() -> bool: return ctx.link.player.x > 1039.0, ctx.link)
	check(await until_fast(func() -> bool: return last("tp ").contains("1041.00"), ctx.link, [drv.landing], 8000), "the ray hits: Rico is placed on the ground (1040) + 1 m: %s" % last("tp "))
	check(last("spawn") == "" and drv.pending["line"] == "", "...and the car still waits: he has not been seen standing there")
	pose(Vector3(1040, 1041, 1996))
	await until_fast(func() -> bool: return drv.pending.get("line", "x") != "", ctx.link, [drv.landing])
	check(drv.pending["line"] == "spawn at 1040.00 1040.80 2000.00 90.0 " + GameDrive.TAGS, "the car's line has the ray height at its own spot: %s" % drv.pending.get("line"))
	check(drv.poll(ctx.link.now_ms()), "Rico there, world ready, landed: the car is sent")
	await until(func() -> bool: return last("spawn") != "", ctx.link)
	check(last("spawn") == "spawn at 1040.00 1040.80 2000.00 90.0 " + GameDrive.TAGS, "spawn at the road point, heading east: %s" % last("spawn"))
	check(said[-1].contains("get in"), "the status bar says what to do: " + said[-1])
	# an object (no height of its own): the game's ground is asked first (the estimate the hold height is made from)
	reset_stub(0, 1040.0)
	drv.drive("ent_box", Vector2.ZERO)
	await until(func() -> bool: return last("tp ").ends_with(" 90.0"), ctx.link)
	check(index_of("ground 1050.00 2050.00") == 0 and last("tp ") == "tp 1046.00 1080.00 2050.00 instant 90.0",
		"an object: the ground asked first, Rico 4 m to its west facing east, held above it: %s" % last("tp "))
	# far: tp load (a loading screen) and the status bar says so; the older drive is given up
	pose(Vector3(5000, 1031, 5000))
	await until(func() -> bool: return ctx.link.player.x > 4999.0, ctx.link)
	drv.drive("ent_road", Vector2(1040, 2003))
	await until(func() -> bool: return last("tp ").contains(" load "), ctx.link)
	check(last("tp ") == "tp 1040.00 1071.60 1996.00 load 180.0" and said[-1].contains("loading"), "4 km away: tp load (%s)" % last("tp "))
	check(not drv.pending.is_empty() and drv.landing.active(), "the new drive replaced the old one")
	drv.poll(ctx.link.now_ms() + GameDrive.WAIT_MS + 1)
	check(drv.pending.is_empty() and said[-1].contains("did not get there") and not drv.landing.active(), "gives up and says so")
	# the collision never comes: the landing says so in the status bar and no car is spawned
	reset_stub(1000000, 1040.0)
	pose(Vector3(1040, 1031, 1996))
	await until(func() -> bool: return ctx.link.player.x < 1041.0, ctx.link)
	drv.drive("ent_road", Vector2(1040, 2003))
	await until_fast(func() -> bool: return ground_polls >= 2, ctx.link, [drv.landing])
	drv.landing.poll(ctx.link.now_ms() + PlayLanding.TIMEOUT_MS + 1)
	check(drv.pending.is_empty() and said[-1].contains("did not load within 90 s") and count("spawn") == 0,
		"no collision: the drive is given up with the landing's message: " + said[-1])
	ctx.link.disconnect_link()


func test_play() -> void:
	print("Play over the link: Rico held until the terrain collision exists")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 4:
		await process_frame
	var bp: BuildPlay = main.build_play
	var link := make_link()
	main.ctx.link = link
	check(await until(func() -> bool: return link.is_connected_to_game(), link), "connected")
	pose(Vector3(0, 1100, 0))
	await until(func() -> bool: return link.has_player, link)
	var t := {"pos": Vector2(-10120.0, 5796.0), "heading": 90.0, "what": "a spot"}
	reset_stub(2, 1060.0)
	bp._play_via_link(link, t, 36.0, "Playing: all good")
	await until(func() -> bool: return last("tp ") != "", link)
	check(last("tp ") == "tp -10120.00 1100.00 5796.00 load 90.0" and index_of("gravity off") < index_of("tp "),
		"gravity off, then tp load 40 m above the ground estimate (1024 + 36): " + last("tp "))
	check(bp.log_pane.banner.text.contains("waits in the air") and bp._busy(), "the banner says why it waits; a second Play is refused meanwhile")
	pose(Vector3(-10120, 1100, 5796))
	await until(func() -> bool: return link.player.x < -10119.0, link)
	check(await until_fast(func() -> bool: return last("tp ").contains(" instant "), link, [bp.landing], 8000), "placed")
	check(last("tp ") == "tp -10120.00 1062.00 5796.00 instant 90.0" and count("tp ") == 2 and index_of("gravity game") > 0,
		"2 m above the ray (1060), gravity back, no earlier placement: " + last("tp "))
	pose(Vector3(-10120, 1062, 5796))
	await until_fast(func() -> bool: return bp.log_pane.banner.text == "Playing: all good", link, [bp.landing])
	check(bp.log_pane.banner.text == "Playing: all good" and not bp.landing.active(), "done: the banner of the flow")
	# unknown ground: floats 200 m up with gravity off as before, nothing to land on
	reset_stub(0, 1060.0)
	bp._play_via_link(link, t, -1.0, "Playing: floats")
	await until(func() -> bool: return bp.log_pane.banner.text == "Playing: floats", link)
	check(count("gravity off") == 1 and last("tp ") == "tp -10120.0 1224.0 5796.0 load 90.0" and ground_polls == 0 and not bp.landing.active(),
		"unknown ground: no landing: " + last("tp "))
	# the collision never comes: a clear message, he stays held
	reset_stub(1000000, 1060.0)
	bp._play_via_link(link, t, 36.0, "Playing: unreachable")
	await until(func() -> bool: return last("tp ") != "", link)
	pose(Vector3(-10120, 1100, 5796))
	await until_fast(func() -> bool: return ground_polls >= 2, link, [bp.landing])
	bp.landing.poll(link.now_ms() + PlayLanding.TIMEOUT_MS + 1)
	check(bp.log_pane.banner.text.contains("did not load within 90 s") and not bp.landing.active() and count("tp ") == 1, "timeout: banner + held: " + bp.log_pane.banner.text)
	# Cancel
	bp._play_via_link(link, t, 36.0, "Playing: x")
	bp.log_pane.cancel_requested.emit()
	check(not bp.landing.active() and bp.log_pane.banner.text.contains("cancelled"), "Cancel stops the wait: " + bp.log_pane.banner.text)
	link.disconnect_link()
	host.queue_free()
	await process_frame


func test_bar() -> void:
	print("the game bar button")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var map := MapView.new()
	map.size = Vector2(800, 600)
	host.add_child(map)
	var ctx := EditorContext.new()
	ctx.doc = make_doc()
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.link = GameLink.new()
	ctx.link.enabled = false
	map.setup(ctx.doc, ctx)
	var ov: GameOverlay = map.game_overlay
	ctx.link.state = GameLink.CONNECTED  # (UI-8b: Drive here is the action game.drive_here, greyed offline: suite ui)
	ctx.link.last_pose_ms = ctx.link.now_ms()
	ov._refresh()
	ov.set_follow(true)  # also turns Editor mode on (LV2)
	check(ov.follow.follow and ov.follow.editor_mode, "Follow + Editor mode on before")
	ctx.selection.set_single("ent_road")
	map.gizmos.anchors["ent_road"] = Vector2(1070, 2001)
	var said: Array = []
	ov.drive.message.connect(func(t: String) -> void: said.append(t))
	ov.drive_here()
	check(not ov.follow.follow and not ov.follow.editor_mode and not ov.ld.on, "Drive here: Follow and Editor mode off")
	check(said.any(func(m: String) -> bool: return m.contains("moving Rico on road_1")), "Drive here started on the selected road (the link is faked here: the landing fails at once): " + str(said))
	ctx.link.state = GameLink.OFFLINE
	host.queue_free()


func test_vehicle_hint() -> void:
	print("Models search: vehicles")
	check(ModelBrowser.is_vehicle_search("old Car") and ModelBrowser.is_vehicle_search("jeep") and not ModelBrowser.is_vehicle_search("barrel")
		and not ModelBrowser.is_vehicle_search("carton"), "a vehicle word (not a part of another word) shows the Drive here hint")
