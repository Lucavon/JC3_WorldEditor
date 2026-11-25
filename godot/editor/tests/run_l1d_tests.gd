extends SceneTree
## L1d tests (own file: run_tests.gd is shared): GameLink against a stub TCP server written in GDScript, camera-follow framing and
## rate limit, map overlay data. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_l1d_tests.gd
## Exit code 0 = all passed. Writes only build/l1d_test/ (workspace-relative). Never touches the game or the real link file.

const TOKEN := "tok123"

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


## The game side of the protocol (docs/research/L1_live_link.md §1): hello <token> first, `#id` echo, JSON lines, pushed events.
class Stub:
	extends RefCounted
	var server := TCPServer.new()
	var port := 0
	var token := TOKEN
	var peers: Array = []  # [{peer: StreamPeerTCP, buf: PackedByteArray, hello: bool}]
	var log: PackedStringArray = PackedStringArray()  # every received line (after the hello)
	var hellos: PackedStringArray = PackedStringArray()
	var silent := false  # no replies at all (timeout test)
	var accepted := 0

	func start(p_port: int = 0) -> bool:
		if server.listen(p_port, "127.0.0.1") != OK:
			return false
		port = server.get_local_port()
		return true

	func stop() -> void:
		server.stop()
		kick()

	func kick() -> void:
		for p in peers:
			p["peer"].disconnect_from_host()
		peers.clear()

	func pump() -> void:
		while server.is_listening() and server.is_connection_available():
			peers.append({"peer": server.take_connection(), "buf": PackedByteArray(), "hello": false})
			accepted += 1
		for p in peers.duplicate():
			var peer: StreamPeerTCP = p["peer"]
			peer.poll()
			if peer.get_status() != StreamPeerTCP.STATUS_CONNECTED:
				peers.erase(p)
				continue
			var n := peer.get_available_bytes()
			if n > 0:
				p["buf"].append_array(peer.get_data(n)[1])
			while true:
				var nl: int = p["buf"].find(10)
				if nl < 0:
					break
				var line: String = p["buf"].slice(0, nl).get_string_from_utf8()
				p["buf"] = p["buf"].slice(nl + 1)
				if not _line(p, line):
					break

	func _line(p: Dictionary, line: String) -> bool:
		var peer: StreamPeerTCP = p["peer"]
		if not p["hello"]:
			hellos.append(line)
			var w := line.split(" ")
			if w.size() < 2 or w[0] != "hello" or w[1] != token:
				peer.disconnect_from_host()
				peers.erase(p)
				return false
			p["hello"] = true
			send(peer, {"ok": true, "proto": 1, "pid": 4242, "build": "stub"})
			return true
		log.append(line)
		if silent:
			return true
		var id := -1
		var body := line
		if line.begins_with("#"):
			var sp := line.find(" ")
			id = int(line.substr(1, sp - 1))
			body = line.substr(sp + 1)
		var reply := {"ok": true, "echo": body}
		if body.begins_with("ground "):
			var a := body.split(" ")
			reply["points"] = [{"x": float(a[1]), "z": float(a[2]), "y": 1100.0, "src": "ray"}]
		if body == "fail":
			reply = {"ok": false, "error": "no such command"}
		if id >= 0:
			reply["id"] = id
		send(peer, reply)
		return true

	func send(peer: StreamPeerTCP, d: Dictionary) -> void:
		peer.put_data((JSON.stringify(d) + "\n").to_utf8_buffer())

	func push_pose(cam_pos: Array, yaw: float, player: Array, fov: float = 50.0) -> void:
		for p in peers:
			if p["hello"]:
				send(p["peer"], {"ev": "pose", "frames": 1, "pos": player,
					"camera": {"mode": "target", "pos": cam_pos, "yaw": yaw, "pitch": -25.0, "fov": fov}})

	func lines_with(prefix: String) -> int:
		var n := 0
		for l in log:
			var body := l.substr(l.find(" ") + 1) if l.begins_with("#") else l
			if body.begins_with(prefix):
				n += 1
		return n


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	Schemas.use_builtin()
	test_static_helpers()
	test_framing_math()
	test_overlay_math()
	await test_link()
	await test_follow()
	await test_map_smoke()
	test_reply_id()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/l1d_test")
	DirAccess.make_dir_recursive_absolute(d)
	return d


func write_link_file(path: String, port: int, token: String = TOKEN, pid: int = 4242) -> void:
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(JSON.stringify({"proto": 1, "port": port, "token": token, "pid": pid, "build": "stub"}))
	f.close()


func pump() -> void:
	if stub != null:
		stub.pump()


## Awaits frames (the stub and the given links are pumped each frame) until cond() or timeout_ms (real time).
func until(cond: Callable, links: Array, timeout_ms: int = 4000) -> bool:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < timeout_ms:
		pump()
		for l: GameLink in links:
			l.poll()
		if cond.call():
			return true
		await process_frame
	return false


# --- pure helpers ----------------------------------------------------------------------------

func test_static_helpers() -> void:
	print("L1d: link file / tp lines")
	var f := _tmp().path_join("link_ok.json")
	write_link_file(f, 27315)
	check(GameLink.read_link_file(f).get("port") == 27315, "link file read: port")
	check(GameLink.read_link_file(_tmp().path_join("nope.json")).is_empty(), "missing link file = {}")
	var bad := FileAccess.open(_tmp().path_join("bad.json"), FileAccess.WRITE)
	bad.store_string("{not json")
	bad.close()
	check(GameLink.read_link_file(_tmp().path_join("bad.json")).is_empty(), "garbage link file = {}")
	check(GameLink.real_link_file().ends_with("jc3mod_link.json") and not FileAccess.file_exists(GameLink.default_link_file()),
		"default link file name")
	var a := BuildRunner.tp_args(Vector2(100.5, -200.25), 12.0, 45.0)
	check(GameLink.tp_lines(Vector2(100.5, -200.25), 12.0, 45.0) == ["tp %s %s %s load %s" % [a[0], a[1], a[2], a[4]]],
		"tp line = game.py tp values (ground known)")
	var b := BuildRunner.tp_args(Vector2(0, 0), -1.0, 0.0)
	check(GameLink.tp_lines(Vector2(0, 0), -1.0, 0.0) == ["gravity off", "tp %s %s %s load %s" % [b[0], b[1], b[2], b[4]]],
		"tp lines: unknown ground floats the player (gravity off first)")


func make_doc() -> Document:
	var doc := Document.new()
	doc.load_entity("layer", "ent_layer", "", {"name": "L", "origin": Vector2(1000, 2000)})
	doc.load_entity("group", "ent_grp", "ent_layer", {"name": "G", "pos": Vector3(100, 0, 50), "yaw": 90.0})
	doc.load_entity("prop", "ent_prop", "ent_grp", {"name": "P", "pos": Vector3(10, 3, 0), "yaw": 0.0, "asset": "models/x.lod"})
	doc.load_entity("water_box", "ent_water", "ent_layer", {"name": "W", "pos": Vector3(50, 1030, 60), "size": [60, 80]})
	doc.load_entity("road", "ent_road", "ent_layer", {"name": "R", "points": [[0, 1100, 0], [200, 1110, 0], [200, 1130, 100]]})
	doc.load_entity("region", "ent_region", "ent_layer", {"name": "Reg", "points": [[0, 0], [400, 0], [400, 300], [0, 300]]})
	doc.load_entity("building", "ent_bld", "ent_layer", {"name": "B", "pos": Vector3(500, 5, 500), "yaw": 0.0})
	doc.load_entity("prop", "ent_sunk", "ent_layer", {"name": "S", "pos": Vector3(5, 1200, 5), "ground": false})
	doc.dirty = false
	return doc


func test_framing_math() -> void:
	print("L1d: framing math (world transform through a parent chain)")
	var doc := make_doc()
	# group at layer origin (1000, 2000) + (100, 50), yaw 90; prop 10 m along the group's +X = world -Z by the spec's R(90)
	var d := GameFollow.describe(doc, "ent_prop")
	check(d["centre"].is_equal_approx(Vector2(1100, 2040)), "parented + rotated prop: world X/Z = %s" % str(d["centre"]))
	check(is_equal_approx(d["y"], 3.0) and not d["abs_y"] and is_equal_approx(d["r"], 4.0), "prop: ground-relative, y 3, radius 4")
	var fr := GameFollow.frame(d, 1100.0)
	check(fr["focus"].is_equal_approx(Vector3(1100, 1103 + 1.6, 2040)), "focus = ground + y + 0.4 r: %s" % str(fr["focus"]))
	check(is_equal_approx(fr["dist"], 25.0), "distance floor 25 m")
	check(fr["line"] == "cam target 1100.00 1104.60 2040.00 25.0 - -25.0 50.0", "line: " + fr["line"])
	check(GameFollow.frame(d, 1100.0, -90.0)["line"].contains(" 25.0 270.0 -25.0 50.0"), "yaw wraps into 0..360")
	check(is_equal_approx(GameFollow.frame(d, NAN)["focus"].y, 1024.0 + 3.0 + 1.6), "unknown ground = sea level")
	# tilted parent chain: follows world_xf3
	doc.load_entity("group", "ent_tilt", "ent_layer", {"name": "T", "pos": Vector3(0, 0, 0), "yaw": 0.0, "tilt": 90.0})
	doc.load_entity("prop", "ent_tp", "ent_tilt", {"name": "TP", "pos": Vector3(10, 0, 0), "asset": "m"})
	var w3: Array = doc.world_xf3("ent_tp")
	var dt := GameFollow.describe(doc, "ent_tp")
	check(is_equal_approx(dt["y"], w3[0].y) and dt["centre"].is_equal_approx(Vector2(w3[0].x, w3[0].z)) and w3[0].y > 9.0,
		"tilted chain: y and X/Z come from the full 3-D transform (y %.2f)" % dt["y"])
	# world-height kinds
	var dw := GameFollow.describe(doc, "ent_water")
	check(dw["abs_y"] and is_equal_approx(dw["y"], 1030.0) and is_equal_approx(dw["r"], 50.0), "water box: world y 1030, radius = half the diagonal")
	check(is_equal_approx(GameFollow.frame(dw, 999.0)["dist"], 125.0), "dist 2.5 r = 125")
	check(GameFollow.describe(doc, "ent_sunk")["abs_y"], "ground:false = world y")
	# curve / polygon: bounding box centre
	var dr := GameFollow.describe(doc, "ent_road")
	check(dr["centre"].is_equal_approx(Vector2(1100, 2050)) and dr["abs_y"] and is_equal_approx(dr["y"], 1113.3333), "road: bbox centre, mean point height")
	var dg := GameFollow.describe(doc, "ent_region")
	check(dg["centre"].is_equal_approx(Vector2(1200, 2150)) and not dg["abs_y"] and is_equal_approx(dg["r"], 250.0), "region: bbox centre, r = half diagonal")
	check(is_equal_approx(GameFollow.frame(dg, 1050.0)["dist"], 625.0), "region distance 2.5 r")
	check(GameFollow.describe(doc, "ent_layer")["centre"].is_equal_approx(Vector2(1000, 2000) + Vector2(2048, 2048)), "layer: middle of its cell")
	check(GameFollow.frame(GameFollow.describe(doc, "ent_layer"), 0.0)["dist"] == GameFollow.MAX_DIST, "huge things are capped at 1500 m")
	check(GameFollow.describe(doc, "nope").is_empty() and GameFollow.frame({}, 0.0).is_empty(), "unknown id = {}")
	check(GameFollow.KIND_RADIUS["building"] == 40.0 and is_equal_approx(GameFollow.frame(GameFollow.describe(doc, "ent_bld"), 1000.0)["dist"], 100.0),
		"building r 40: distance 100")


func test_overlay_math() -> void:
	print("L1d: overlay math")
	check(GameOverlay.dir_of(0.0).is_equal_approx(Vector2(0, -1)), "yaw 0 = north = up on the map")
	check(GameOverlay.dir_of(90.0).is_equal_approx(Vector2(1, 0)), "yaw 90 = east = right")
	check(GameOverlay.dir_of(180.0).is_equal_approx(Vector2(0, 1)), "yaw 180 = south = down")
	check(absf(GameOverlay.hfov_of(50.0) - 79.2) < 0.2, "50° vertical = %.1f° horizontal at 16:9" % GameOverlay.hfov_of(50.0))
	var w := GameOverlay.wedge_points(Vector2(100, 100), 90.0, 80.0, 40.0, 8)
	check(w.size() == 10 and w[0] == Vector2(100, 100), "wedge: apex + 9 arc points")
	check(w[5].is_equal_approx(Vector2(140, 100)) or w[5].distance_to(Vector2(140, 100)) < 4.0, "wedge middle points along the view direction")
	check(absf(w[1].distance_to(w[0]) - 40.0) < 0.01 and absf(w[9].distance_to(w[0]) - 40.0) < 0.01, "wedge radius")


# --- the link against the stub ---------------------------------------------------------------

func test_link() -> void:
	print("L1d: GameLink against the stub server")
	stub = Stub.new()
	check(stub.start(), "stub server listening on a free port (%d)" % stub.port)
	var file := _tmp().path_join("jc3mod_link.json")
	DirAccess.remove_absolute(file)
	var link := GameLink.new()
	link.link_file = file
	link.retry_ms = 80
	var states: Array = []
	link.link_state.connect(func(s: String) -> void: states.append(s))
	var poses: Array = []
	link.pose_changed.connect(func(c: Dictionary, p: Vector3) -> void: poses.append([c, p]))
	# game absent
	for i in 5:
		link.poll()
		await process_frame
	check(link.state == GameLink.OFFLINE and states.is_empty() and link.last_error.begins_with("no link file"), "no link file: stays offline quietly")
	var offline_reply := {}
	link.request("status", func(r: Dictionary) -> void: offline_reply.merge(r, true))
	check(offline_reply.get("ok", true) == false and offline_reply.get("error") == "offline", "request while offline fails at once")
	# wrong token
	write_link_file(file, stub.port, "WRONG")
	await create_timer(0.1).timeout
	check(await until(func() -> bool: return stub.hellos.size() >= 1, [link]), "wrong token: the stub got a hello")
	check(await until(func() -> bool: return link.state == GameLink.OFFLINE and link.last_error.begins_with("closed after hello"), [link]),
		"wrong token: closed without a reply -> offline (%s)" % link.last_error)
	# right token
	write_link_file(file, stub.port)
	check(await until(func() -> bool: return link.state == GameLink.CONNECTED, [link]), "right token: connected after the retry")
	check(stub.hellos[stub.hellos.size() - 1] == "hello %s godot_editor quiet" % TOKEN, "hello line: '%s'" % stub.hellos[stub.hellos.size() - 1])
	check(link.hello.get("proto") == 1 and int(link.hello.get("pid", 0)) == 4242, "hello reply kept (proto 1, pid 4242)")
	check(await until(func() -> bool: return stub.lines_with("watch pose 10") == 1, [link]), "watch pose 10 sent after hello (with an id)")
	check(stub.log[0].begins_with("#1 "), "ids start at 1: '%s'" % stub.log[0])
	check("connecting" in states and states[states.size() - 1] == GameLink.CONNECTED, "link_state: %s" % str(states))
	# ids + callbacks, out of order is fine: both come back to the right callback
	var got: Array = []
	var id_a := link.request("status", func(r: Dictionary) -> void: got.append(["a", r.get("echo"), int(r.get("id"))]))
	var id_b := link.request("ping", func(r: Dictionary) -> void: got.append(["b", r.get("echo"), int(r.get("id"))]))
	check(id_b == id_a + 1, "ids increase")
	check(await until(func() -> bool: return got.size() == 2, [link]), "both replies arrived")
	check(got[0] == ["a", "status", id_a] and got[1] == ["b", "ping", id_b], "each callback got its own reply (echo + id)")
	var aw: Dictionary = await _await_call(link, "ground 10 20")
	check(aw.get("ok") == true and aw["points"][0]["y"] == 1100.0, "call_async returns the reply")
	var fail_reply := {}
	link.request("fail", func(r: Dictionary) -> void: fail_reply.merge(r, true))
	check(await until(func() -> bool: return not fail_reply.is_empty(), [link]) and fail_reply.get("ok") == false, "an error reply reaches the callback")
	var failed: Array = []
	link.command_failed.connect(func(l: String, e: String) -> void: failed.append([l, e]))
	link.fire("fail")
	check(await until(func() -> bool: return failed.size() == 1, [link]) and failed[0][1] == "no such command", "fire(): a failed reply raises command_failed")
	# timeout
	stub.silent = true
	var to := {}
	link.request("status", func(r: Dictionary) -> void: to.merge(r, true), 150)
	check(await until(func() -> bool: return not to.is_empty(), [link]) and str(to.get("error")).begins_with("timeout"), "no reply: timeout error (%s)" % str(to.get("error")))
	stub.silent = false
	# pose events -> signal + overlay data
	stub.push_pose([100.0, 50.0, -200.0], 90.0, [10.0, 1030.0, -20.0])
	check(await until(func() -> bool: return poses.size() == 1, [link]), "pose event -> pose_changed")
	check(link.camera["yaw"] == 90.0 and link.camera["pos"] == [100.0, 50.0, -200.0] and link.has_player and link.player == Vector3(10, 1030, -20),
		"camera + player stored")
	var ov := GameOverlay.new()
	ov.link = link
	ov.follow = GameFollow.new()
	var m := ov.markers()
	check(m["camera"]["pos"] == Vector2(100, -200) and m["camera"]["yaw"] == 90.0 and absf(m["camera"]["hfov"] - 79.2) < 0.2, "overlay camera marker (X/Z from [x, y, z])")
	check(m["player"]["pos"] == Vector2(10, -20), "overlay player marker")
	check(ov.chip_state() == "connected" and ov.chip_text() == "Game: connected", "chip: connected")
	ov.follow.follow = true
	check(ov.chip_state() == "follow_wait" and ov.chip_text().begins_with("Game: Follow waiting"), "chip: Follow on, nothing framed yet: waiting (LV2)")
	ov.follow.sent_count = 1  # a frame went out; the stub's pose says camera mode "target" in a loaded world
	check(ov.chip_state() == "following" and ov.chip_text() == "Game: following", "chip: following")
	# reconnect: the game side drops everyone
	var pending := {}
	stub.silent = true
	link.request("status", func(r: Dictionary) -> void: pending.merge(r, true), 5000)
	await until(func() -> bool: return stub.lines_with("status") >= 1, [link])
	states.clear()
	stub.kick()
	check(await until(func() -> bool: return link.state == GameLink.OFFLINE, [link]), "the game closes the socket -> offline")
	check(pending.get("ok", true) == false and str(pending.get("error")).contains("closed"), "pending request fails on loss: %s" % str(pending.get("error")))
	check(link.camera.is_empty() and ov.markers().is_empty() and ov.chip_state() == "not_running", "pose forgotten while offline: no markers (chip: not running)")
	stub.silent = false
	var watches := stub.lines_with("watch pose")
	check(await until(func() -> bool: return link.state == GameLink.CONNECTED, [link]), "auto-reconnect (game still there)")
	check(await until(func() -> bool: return stub.lines_with("watch pose") == watches + 1, [link]), "watch pose sent again after the reconnect")
	check(states == ["offline", "connecting", "connected"], "state sequence: %s" % str(states))
	# game gone for good: link file removed + stub stopped
	stub.stop()
	DirAccess.remove_absolute(file)
	check(await until(func() -> bool: return link.state == GameLink.OFFLINE, [link]), "stub stopped -> offline")
	for i in 40:
		link.poll()
		await process_frame
	check(link.state == GameLink.OFFLINE and link.last_error.begins_with("no link file"), "no link file again: keeps retrying quietly, no crash")
	# stale link file: nothing listens on the port any more -> never connects, no freeze
	write_link_file(file, stub.port)
	var t0 := Time.get_ticks_msec()
	for i in 60:
		link.poll()
		await process_frame
	check(link.state != GameLink.CONNECTED and Time.get_ticks_msec() - t0 < 5000, "dead port: polling never blocks (%d ms)" % (Time.get_ticks_msec() - t0))
	# pid mismatch is refused
	stub = Stub.new()
	stub.start()
	write_link_file(file, stub.port, TOKEN, 999)
	await until(func() -> bool: return link.last_error.begins_with("stale link file"), [link])
	check(link.state != GameLink.CONNECTED and link.last_error.begins_with("stale link file"), "link file pid differs from hello pid: refused (%s)" % link.last_error)
	# set_enabled(false) closes and stops retrying
	write_link_file(file, stub.port)
	check(await until(func() -> bool: return link.state == GameLink.CONNECTED, [link]), "connected again with the right pid")
	link.set_enabled(false)
	check(link.state == GameLink.OFFLINE, "disabled: socket closed")
	var accepted := stub.accepted
	for i in 30:
		link.poll()
		stub.pump()
		await process_frame
	check(stub.accepted == accepted, "disabled: no reconnect attempts")
	link.free()
	ov.free()
	stub.stop()


func _await_call(link: GameLink, line: String) -> Dictionary:
	var box := {}
	var runner := func() -> void:
		box["r"] = await link.call_async(line)
	runner.call()
	await until(func() -> bool: return box.has("r"), [link])
	return box.get("r", {})


# --- follow ----------------------------------------------------------------------------------

func test_follow() -> void:
	print("L1d: camera follow against the stub")
	stub = Stub.new()
	stub.start()
	var file := _tmp().path_join("jc3mod_link2.json")
	write_link_file(file, stub.port)
	var link := GameLink.new()
	link.link_file = file
	link.retry_ms = 60
	var doc := make_doc()
	var fol := GameFollow.new()
	fol.setup(doc, link)
	# Follow before the game is there: nothing is sent, nothing breaks
	fol.set_follow(true)
	doc.bus.selection_changed.emit("ent_water")
	check(not fol.flush(1000) and fol.sent_count == 0, "follow on while offline: nothing sent")
	check(await until(func() -> bool: return link.state == GameLink.CONNECTED, [link]), "link comes up")
	await until(func() -> bool: return stub.lines_with("watch pose") == 1, [link])
	stub.push_pose([5.0, 60.0, 5.0], 135.0, [0.0, 1030.0, 0.0])
	await until(func() -> bool: return link.camera.has("yaw"), [link])
	# the connection re-sent the pending frame: first frame takes the game camera's yaw
	check(fol.flush(10000), "connected: the pending frame goes out")
	await until(func() -> bool: return stub.lines_with("cam target") == 1, [link])
	var first := _last(stub, "cam target")
	check(first == "cam target 1050.00 1050.00 2060.00 125.0 135.0 -25.0 50.0", "first frame: abs-y water box, yaw 135 from the game: '%s'" % first)
	# rate limit and de-duplication
	var base := 20000
	doc.bus.selection_changed.emit("ent_water")
	check(fol.flush(base), "selection: sends at once")
	var n0 := fol.sent_count
	for i in 10:
		doc.set_property("ent_water", "pos", Vector3(50 + i + 1, 1030, 60))
	check(not fol.flush(base + 10), "10 ms later: held back (≤ 30 Hz)")
	check(not fol.flush(base + 33), "33 ms: still held back")
	check(fol.flush(base + 34), "34 ms: sent (latest value only)")
	check(fol.sent_count == n0 + 1, "10 edits -> one command")
	check(_last_line_of(fol).contains("1060.00 1050.00 2060.00"), "the command carries the last position: %s" % _last_line_of(fol))
	check(not fol.flush(base + 100), "nothing changed: nothing sent")
	check(_last_line_of(fol).contains(" - -25.0 50.0"), "later frames keep the yaw ('-')")
	doc.set_property("ent_water", "pos", Vector3(60, 1030, 60))  # same text again after a no-op write
	check(not fol.flush(base + 200), "same frame text: not sent twice")
	# a 1 s drag at 100 Hz of edits
	var sent := fol.sent_count
	var t := base + 1000
	for i in 100:
		doc.set_property("ent_water", "pos", Vector3(60 + i * 2, 1030, 60))
		fol.flush(t)
		t += 10
	var dragged := fol.sent_count - sent
	check(dragged >= 25 and dragged <= 30, "1 s drag, edits every 10 ms: %d commands (≤ 30 Hz)" % dragged)
	fol.flush(t + 50)
	check(_last_line_of(fol).contains("cam target %.2f " % (1000 + 60 + 99 * 2.0)), "the last position of the drag is sent: %s" % _last_line_of(fol))
	# changes of other entities do not matter, ancestors' do
	sent = fol.sent_count
	doc.bus.selection_changed.emit("ent_prop")
	await until(func() -> bool: return stub.lines_with("ground ") >= 1, [link])
	t += 2000
	check(not fol.flush(t), "prop on unknown ground: held back for the game's answer")
	check(await until(func() -> bool: return not is_nan(fol.ground_y(Vector2(1100, 2040))), [link]), "the game's ground was asked and cached (1100)")
	check(fol.flush(t + 10), "then the prop is framed")
	await until(func() -> bool: return stub.lines_with("cam target") >= 2, [link])
	check(_last_line_of(fol) == "cam target 1100.00 1104.60 2040.00 25.0 - -25.0 50.0", "prop framed on the game's ground (1100 + 3 + 0.4 r): %s" % _last_line_of(fol))
	sent = fol.sent_count
	doc.set_property("ent_water", "pos", Vector3(1, 1030, 1))
	check(not fol.flush(t + 5000), "an unrelated entity changed: no frame")
	doc.set_property("ent_grp", "pos", Vector3(300, 0, 50))  # the selected prop's parent moves (new ground cell: asked again)
	check(not fol.flush(t + 6000), "parent of the selection moved: waits for the new ground")
	check(await until(func() -> bool: return not is_nan(fol.ground_y(Vector2(1300, 2040))), [link]), "ground for the new place")
	check(fol.flush(t + 6100) and fol.sent_count == sent + 1, "the parent of the selection moved: re-framed")
	check(_last_line_of(fol).begins_with("cam target 1300.00 "), "new world X includes the parent chain (1300): %s" % _last_line_of(fol))
	# editor mode + hand-back
	fol.set_editor_mode(true)
	await until(func() -> bool: return stub.lines_with("editor on") == 1, [link])
	check(stub.lines_with("editor on") == 1, "Editor mode sends `editor on`")
	var offs := stub.lines_with("cam off")
	fol.set_follow(false)
	await until(func() -> bool: return stub.lines_with("cam off") == offs + 1, [link])
	check(stub.lines_with("cam off") == offs + 1, "Follow off hands the camera back (`cam off`)")
	check(not fol.flush(t + 9000), "follow off: selection changes send nothing")
	doc.bus.selection_changed.emit("ent_water")
	check(not fol.flush(t + 9100) and not fol.is_active(), "still nothing while off")
	# reconnect while following: frame + editor mode are re-sent
	fol.set_follow(true)
	fol.flush(t + 20000)
	var cams := stub.lines_with("cam target")
	var eds := stub.lines_with("editor on")
	stub.kick()
	await until(func() -> bool: return link.state == GameLink.OFFLINE, [link])
	check(not fol.flush(t + 21000), "offline: nothing to send")
	check(await until(func() -> bool: return link.state == GameLink.CONNECTED, [link]), "reconnected")
	check(await until(func() -> bool: return stub.lines_with("editor on") == eds + 1, [link]), "editor mode re-sent after the reconnect")
	check(fol.flush(t + 30000), "frame re-sent after the reconnect")
	await until(func() -> bool: return stub.lines_with("cam target") == cams + 1, [link])
	check(stub.lines_with("cam target") == cams + 1, "the game saw the frame again")
	# entity removed: selection forgotten
	doc.bus.entity_removed.emit("ent_water")
	check(fol.selected_id() == "", "removed selection is forgotten")
	fol.free()
	link.free()
	stub.stop()


func _last(s: Stub, prefix: String) -> String:
	for i in range(s.log.size() - 1, -1, -1):
		var l: String = s.log[i]
		var body := l.substr(l.find(" ") + 1) if l.begins_with("#") else l
		if body.begins_with(prefix):
			return body
	return ""


func _last_line_of(f: GameFollow) -> String:
	return f.last_line


# --- map smoke -------------------------------------------------------------------------------

## A reply whose payload has its own "id" (a picked static: "locations/...#fl5") still answers its request (the DLL prefixes the
## request id; JSON keeps the last key, so the id must come from the prefix). Pick from game timed out on every static before.
func test_reply_id() -> void:
	print("L1d: reply ids come from the line's prefix")
	check(GameLink.request_id_of('{"id":12,"ok":true,"kind":"static","id":"locations/x#fl5"}') == 12 and GameLink.request_id_of('{"ev":"pose"}') == -1
		and GameLink.request_id_of('{"id":"x"}') == -1, "request_id_of")
	var link := GameLink.new()
	var got: Array = []
	link._phase = 3
	link._pending[7] = {"cb": func(r: Dictionary) -> void: got.append(r), "line": "pick", "deadline": link.now_ms() + 5000}
	link._on_line('{"id":7,"ok":true,"hit":true,"kind":"static","loc":"locations/x","id":"locations/x#fl5","set":"fl"}')
	check(got.size() == 1 and str(got[0].get("id")) == "locations/x#fl5" and got[0].get("kind") == "static" and not link._pending.has(7),
		"a static pick reply reaches its callback (with the static's own id)")
	link.free()


func test_map_smoke() -> void:
	print("L1d: MapView hosts the overlay")
	var doc: Document = StubProjectLoader.new().make_test_project()
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(doc)
	map.game_overlay.link.set_enabled(false)  # this suite never talks to a real game
	await process_frame
	check(map.game_overlay != null and map.game_overlay.link != null and map.game_overlay.follow != null, "MapView has a GameOverlay with link + follow")
	check(map.game_overlay.get("bar") == null and map.get_node_or_null("game_link_bar") == null,
		"UI-8b: no bar over the map (its controls are actions in the violet toolbar group / Game camera ▾: suite ui)")
	check(map.game_overlay.chip_state() in ["offline", "connecting", "connected", "not_running", "link_off"], "chip state is a known one: " + map.game_overlay.chip_state())
	map.game_overlay.link.camera = {"pos": [-12000.0, 1100.0, 4500.0], "yaw": 45.0, "fov": 50.0}
	map.queue_redraw()
	await process_frame
	await process_frame
	check(true, "draw with the overlay did not crash")
	map.queue_free()
	await process_frame
