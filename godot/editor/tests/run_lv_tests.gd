extends SceneTree
## LV tests: the Live view panel (ui/panels/live_view_panel.gd), Bring Rico + look_at(rect) + Follow after a game restart
## (ui/game_follow.gd), KA keep-alive and world_ready (core/game_link.gd), all against a stub TCP server in GDScript (stub JPEGs).
## Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_lv_tests.gd
## Exit code 0 = all passed. Writes only build/lv_test/. Never touches the game or the real link file.

const TOKEN := "lvtok"

var fails := 0
var checks := 0
var stub: Stub


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


## The game side: hello, `#id` echo, `frame` (a 64x36 JPEG, seq = `seq`), poses pushed on demand.
class Stub:
	extends RefCounted
	var server := TCPServer.new()
	var port := 0
	var peers: Array = []
	var log: PackedStringArray = PackedStringArray()
	var seq := 1
	var jpg := ""

	func start() -> bool:
		var img := Image.create(64, 36, false, Image.FORMAT_RGB8)
		img.fill(Color(0.2, 0.6, 0.3))
		jpg = Marshalls.raw_to_base64(img.save_jpg_to_buffer(0.7))
		if server.listen(0, "127.0.0.1") != OK:
			return false
		port = server.get_local_port()
		return true

	func kick() -> void:
		for p in peers:
			p["peer"].disconnect_from_host()
		peers.clear()

	func pump() -> void:
		while server.is_listening() and server.is_connection_available():
			peers.append({"peer": server.take_connection(), "buf": PackedByteArray(), "hello": false})
		for p in peers.duplicate():
			var peer: StreamPeerTCP = p["peer"]
			peer.poll()
			if peer.get_status() != StreamPeerTCP.STATUS_CONNECTED:
				peers.erase(p)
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
			p["hello"] = line.begins_with("hello " + TOKEN)
			send(p["peer"], {"ok": true, "proto": 1, "pid": 4242})
			return
		log.append(line)
		var id := -1
		var body := line
		if line.begins_with("#"):
			id = int(line.substr(1, line.find(" ") - 1))
			body = line.substr(line.find(" ") + 1)
		var reply := {"ok": true, "echo": body}
		if body.begins_with("frame"):
			reply = {"ok": true, "w": 64, "h": 36, "seq": seq, "jpg_b64": jpg}
		elif body.begins_with("ground "):
			var a := body.split(" ")
			reply["points"] = [{"x": float(a[1]), "z": float(a[2]), "y": 1100.0}]
		if id >= 0:
			reply["id"] = id
		send(p["peer"], reply)

	func send(peer: StreamPeerTCP, d: Dictionary) -> void:
		peer.put_data((JSON.stringify(d) + "\n").to_utf8_buffer())

	func pose(player: Array, world: bool = true, teleporting: bool = false) -> void:
		for p in peers:
			if p["hello"]:
				send(p["peer"], {"ev": "pose", "world": world, "teleporting": teleporting, "player": true, "pos": player,
					"camera": {"mode": "target", "pos": [player[0], player[1] + 30.0, player[2]], "yaw": 90.0, "pitch": -25.0, "fov": 50.0}})

	func count(prefix: String) -> int:
		var n := 0
		for l in log:
			var body := l.substr(l.find(" ") + 1) if l.begins_with("#") else l
			if body.begins_with(prefix):
				n += 1
		return n

	func last(prefix: String) -> String:
		for i in range(log.size() - 1, -1, -1):
			var body := log[i].substr(log[i].find(" ") + 1) if log[i].begins_with("#") else log[i]
			if body.begins_with(prefix):
				return body
		return ""


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	Schemas.use_builtin()
	stub = Stub.new()
	stub.start()
	test_pure()
	await test_live_view()
	await test_follow_restart_and_rico()
	await test_keepalive()
	await test_follow_bar()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func make_link() -> GameLink:
	var d := BuildRunner.workspace().path_join("build/lv_test")
	DirAccess.make_dir_recursive_absolute(d)
	var file := d.path_join("jc3mod_link.json")
	var f := FileAccess.open(file, FileAccess.WRITE)
	f.store_string(JSON.stringify({"proto": 1, "port": stub.port, "token": TOKEN, "pid": 4242}))
	f.close()
	var link := GameLink.new()
	link.link_file = file
	link.retry_ms = 60
	return link


func until(cond: Callable, link: GameLink, ms: int = 4000) -> bool:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		stub.pump()
		link.poll()
		if cond.call():
			return true
		await process_frame
	return false


## flush(now) until a frame goes out (the first frame at a spot waits for the stub's `ground` answer). True = sent.
func flush_until(fol: GameFollow, link: GameLink, now: int) -> bool:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < 3000:
		stub.pump()
		link.poll()
		if fol.flush(now):
			return true
		await process_frame
	return false


func make_doc() -> Document:
	var doc := Document.new()
	doc.load_entity("layer", "ent_layer", "", {"name": "L", "origin": Vector2(0, 0)})
	doc.load_entity("building", "ent_near", "ent_layer", {"name": "Near", "pos": Vector3(100, 5, 0), "yaw": 0.0})
	doc.load_entity("building", "ent_450", "ent_layer", {"name": "At 450", "pos": Vector3(450, 5, 0), "yaw": 0.0})
	doc.load_entity("building", "ent_2k", "ent_layer", {"name": "At 2 km", "pos": Vector3(2000, 5, 0), "yaw": 0.0})
	doc.dirty = false
	return doc


func test_pure() -> void:
	print("LV: pure helpers")
	check(GameFollow.bring_mode(450.0) == "instant" and GameFollow.bring_mode(500.0) == "instant" and GameFollow.bring_mode(501.0) == "load",
		"Bring Rico: instant up to 500 m, load beyond")
	check(LiveViewPanel.camera_text({"pos": [1.0, 2.0, 3.0], "yaw": -90.0}, Vector2i(640, 360)) == "x 1 · y 2 · z 3 · heading 270° · 640×360",
		"camera line under the picture")


func test_live_view() -> void:
	print("LV: the live view panel")
	var link := make_link()
	var ctx := EditorContext.new()
	ctx.link = link
	var panel := LiveViewPanel.new()
	panel.setup(ctx)
	panel.set_process(false)  # the test ticks it
	panel.size = Vector2(320, 240)
	root.add_child(panel)
	check(not panel.tick(1000) and panel.note.text.begins_with("Not connected") and panel.banner.visible and panel.banner.text == "Game not running",
		"offline: no request; the picture itself says \"Game not running\", the note how to connect")
	check(await until(func() -> bool: return link.state == GameLink.CONNECTED, link), "link up")
	panel.visible = false
	check(not panel.tick(100000) and stub.count("frame") == 0, "hidden panel: sends nothing")
	panel.visible = true
	check(panel.tick(200000), "visible + connected: asks for a frame")
	await until(func() -> bool: return panel.frames_shown == 1, link)
	check(stub.last("frame") == "frame 640" and panel.frames_shown == 1 and panel.seq == 1 and panel.image.texture != null and
		Vector2i(panel.image.texture.get_size()) == Vector2i(64, 36), "the stub's JPEG is shown (seq 1, 64x36)")
	check(panel.note.text == "", "live: no warning under the picture")
	# rate: at most HZ a second, one in flight
	var n0 := panel.requests
	var t := 300000
	var sent := 0
	for i in 40:  # 2 s of 20 Hz ticks
		t += 50
		if panel.tick(t):
			sent += 1
		await until(func() -> bool: return not link.stream_busy("frame"), link, 500)
	check(sent >= 7 and sent <= 9, "rate: %d requests in 2 s (4 Hz)" % sent)
	check(panel.requests == n0 + sent, "every request counted")
	# the game stops presenting: same seq for STALE_MS -> said so
	var shown := panel.frames_shown
	panel._refresh_note(link.now_ms() + LiveViewPanel.STALE_MS + 100)
	check(panel.frames_shown == shown and panel.note.text.begins_with("The game is not rendering"), "same picture for 2.5 s: 'not rendering'")
	stub.seq = 2
	panel.tick(t + 1000)
	await until(func() -> bool: return panel.seq == 2, link)
	check(panel.seq == 2 and panel.note.text == "" and not panel.banner.visible, "a new picture: live again, no banner")
	# the game dies: the old picture stays, but says so on itself (tester-b r5)
	link.disconnect_link()
	link.enabled = false
	panel.tick(t + 2000)
	check(panel.banner.visible and panel.banner.text == "Game not running" and panel.image.modulate.a < 1.0, "game gone: \"Game not running\" on the dimmed picture")
	link.enabled = true
	# click mapping: U V on the drawn (letterboxed, aspect kept) picture inside the image rect
	var isz: Vector2 = panel.image.size
	var k := minf(isz.x / 64.0, isz.y / 36.0)
	var o := (isz - Vector2(64, 36) * k) * 0.5
	var c = panel.uv_at(isz * 0.5)
	var tl = panel.uv_at(o + Vector2(0.01, 0.01))
	check(c is Vector2 and c.distance_to(Vector2(0.5, 0.5)) < 0.01 and tl is Vector2 and tl.distance_to(Vector2.ZERO) < 0.01,
		"click: U V on the drawn picture (centre 0.5 0.5, top-left 0 0; image %s)" % str(isz))
	check(panel.uv_at(o - Vector2(2, 2)) == null, "click outside the picture (letterbox): no pick")
	link.disconnect_link()
	panel.queue_free()


func test_follow_restart_and_rico() -> void:
	print("LV: Follow after a restart, Bring Rico, look_at")
	var link := make_link()
	var doc := make_doc()
	var fol := GameFollow.new()
	fol.setup(doc, link)
	fol.set_follow(true)
	fol.set_editor_mode(true)
	check(await until(func() -> bool: return link.state == GameLink.CONNECTED, link), "link up")
	stub.pose([0.0, 1030.0, 0.0])
	await until(func() -> bool: return link.world_ready, link)
	doc.bus.selection_changed.emit("ent_near")
	check(await flush_until(fol, link, 10000) and fol.tp_count == 0, "100 m from Rico: framed, no Bring Rico")
	# a game restart: the connection drops, the new game says hello while still loading
	stub.kick()
	check(await until(func() -> bool: return link.state == GameLink.OFFLINE, link), "game gone: offline")
	check(not link.world_ready, "offline: world not ready")
	check(await until(func() -> bool: return link.state == GameLink.CONNECTED, link), "the restarted game: connected again")
	var cams := stub.count("cam target")
	var eds := stub.count("editor on")
	stub.pose([0.0, 1030.0, 0.0], false)
	await until(func() -> bool: return link.poses_this_link > 0 and not link.world_ready, link)
	check(not fol.flush(20000), "its world is loading: the frame waits (a camera set now would be lost)")
	stub.pose([0.0, 1030.0, 0.0], true)
	await until(func() -> bool: return link.world_ready, link)
	check(await flush_until(fol, link, 30000), "world ready: the frame goes out again, no re-toggle")
	await until(func() -> bool: return stub.count("cam target") > cams and stub.count("editor on") > eds, link)
	check(stub.count("cam target") > cams and stub.count("editor on") > eds, "... cam target and editor on re-sent")
	# Bring Rico
	doc.bus.selection_changed.emit("ent_450")
	check(await flush_until(fol, link, 40000) and fol.tp_count == 1 and fol.last_tp.ends_with(" instant") and fol.last_tp.begins_with("tp 450.00 "),
		"450 m: Rico moved under the camera, instant (%s)" % fol.last_tp)
	await until(func() -> bool: return stub.count("tp ") == 1, link)
	check(stub.last("tp ") == fol.last_tp, "... sent to the game")
	doc.bus.selection_changed.emit("ent_2k")
	check(await flush_until(fol, link, 41000) and fol.tp_count == 1, "within 3 s of the last: no second teleport")
	fol.mark_dirty(true)
	check(await flush_until(fol, link, 44000) and fol.tp_count == 2 and fol.last_tp.ends_with(" load"), "2 km: tp load (a loading screen; status says so)")
	stub.pose([2000.0, 1030.0, 0.0])
	await until(func() -> bool: return link.player.x > 1999.0, link)
	fol.mark_dirty(true)
	check(await flush_until(fol, link, 50000) and fol.tp_count == 2, "Rico is there now: no teleport")
	fol.set_editor_mode(false)
	doc.bus.selection_changed.emit("ent_near")
	check(await flush_until(fol, link, 60000) and fol.tp_count == 2, "Editor mode off: never")
	fol.set_editor_mode(true)
	fol.bring_rico = false
	fol.mark_dirty(true)
	check(await flush_until(fol, link, 70000) and fol.tp_count == 2, "Bring Rico switched off: never")
	# look_at(rect): frames the rectangle until the selection changes
	fol.look_at(Rect2(Vector2(300, 300), Vector2(200, 100)))
	check(await flush_until(fol, link, 80000) and fol.last_line.begins_with("cam target 400.00 ") and fol.last_line.contains(" 350.00 "),
		"look_at(rect): the camera frames the rectangle's centre (%s)" % fol.last_line)
	link.disconnect_link()


func test_keepalive() -> void:
	print("KA: keep-alive ping while the editor is used")
	var link := make_link()
	check(await until(func() -> bool: return link.state == GameLink.CONNECTED, link), "link up")
	var t := link.now_ms()
	check(not link.keep_alive(t), "no user input yet: no ping (an idle editor lets the game close)")
	var ev := InputEventKey.new()
	ev.keycode = KEY_A
	ev.pressed = true
	link._input(ev)
	check(link.keep_alive(link.now_ms()) and link.keepalive_sent == 1, "a key pressed in the editor: ping")
	await until(func() -> bool: return stub.count("ping") == 1, link)
	check(stub.count("ping") == 1, "... the game got it")
	link.note_input()
	check(not link.keep_alive(link.now_ms() + 30000), "30 s later: no second ping (once a minute)")
	link._last_input = link.now_ms() - GameLink.KEEPALIVE_MS - 1
	link._last_keepalive = link.now_ms() - GameLink.KEEPALIVE_MS - 1
	check(not link.keep_alive(link.now_ms()), "no input for a minute: no ping")
	link.note_input()
	check(link.keep_alive(link.now_ms()) and link.keepalive_sent == 2, "input again, a minute after the last ping: ping")
	link.disconnect_link()


func test_follow_bar() -> void:
	print("LV2: Follow on the game bar")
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
	ctx.link.enabled = false  # never connects: the state is set by hand
	map.setup(ctx.doc, ctx)
	var ov: GameOverlay = map.game_overlay
	ctx.link.state = GameLink.CONNECTED
	ctx.link.last_pose_ms = ctx.link.now_ms()
	ov._refresh()
	var said: Array = []
	ov.follow.message.connect(func(t: String) -> void: said.append(t))
	ov.set_follow(true)  # UI-8b: the action game.follow (Game camera ▾) runs this
	check(ov.follow.follow and ov.follow.editor_mode, "Follow on: Editor mode (and so Bring Rico) on with it")
	check(said.size() == 1 and said[0].contains("Editor mode"), "... the status bar says why")
	check(ov.chip_state() == "follow_wait" and ov.chip_text().contains("loading"), "no world yet: '%s'" % ov.chip_text())
	ctx.link.world_ready = true
	check(ov.chip_state() == "follow_wait" and ov.chip_text() == "Game: Follow waiting for the game...", "world, but no frame applied yet: waiting")
	ov.follow.sent_count = 1
	ctx.link.camera = {"mode": "target"}
	check(ov.chip_state() == "following", "a frame applied in a loaded world: following")
	ov.set_follow(false)
	ov.follow.set_editor_mode(false)
	said.clear()
	ov.set_follow(true)
	ov.follow.set_editor_mode(false)  # Editor mode off again (script / Drive here): Follow keeps going without it
	check(ov.follow.follow and not ov.follow.editor_mode, "Editor mode off again by hand: Follow stays on (Bring Rico then greys: suite ui)")
	ctx.link.state = GameLink.OFFLINE
	host.queue_free()

