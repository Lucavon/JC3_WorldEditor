extends SceneTree
## LM tests: LiveObjects (core/live_objects.gd) + GameLink.stream against a stub link that answers `obj get` / `obj move` like the
## D1 DLL (batch replies, motion, refusals). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_lm_tests.gd
## Exit code 0 = all passed. Writes only build/lm_test/.

const TOKEN := "lm-token"
const BOX := "0000000000b1"  # the prop
const PART := "0000000000b2"  # its prefab part, 1 m east of it
const CON := "0000000000c1"  # a CConstraint part: not sent
const NESTED := "0000000000b3"  # a sub-object below PART (its `nested` list): the DLL moves it with PART: not sent
const BARREL := "0000000000d1"  # dynamic (motion 3)
const BAD := "000000000bad"  # refused by the game
const VANILLA := "22c44c0a93ed"
const LIGHT := "0000000000e1"  # a CDynamicLightObject (LM2)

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


class Stub:
	extends RefCounted
	var server := TCPServer.new()
	var port := 0
	var peers: Array = []
	var gets: PackedStringArray = PackedStringArray()
	var moves: Array = []  # [msec, {oid: 16 floats}]
	var any_moves: Array = []  # LM2: {oid: 16 floats} of the lines that ended in `any`
	var game: Dictionary = {}  # oid -> {xf, motion}

	func start() -> bool:
		if server.listen(0, "127.0.0.1") != OK:
			return false
		port = server.get_local_port()
		return true

	func kick() -> void:
		for p in peers:
			p["peer"].disconnect_from_host()
		peers.clear()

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
			_send(p["peer"], {"ok": true, "proto": 1, "pid": 4242})
			return
		var id := int(line.substr(1, line.find(" ") - 1))
		var w := line.substr(line.find(" ") + 1).split(" ")
		var reply := {"ok": true, "id": id}
		if w[0] == "obj" and w[1] == "get":
			gets.append(w[2])
			var g: Dictionary = game.get(w[2], {})
			if g.is_empty():
				reply.merge({"found": false, "oid": w[2]})
			else:
				reply.merge({"found": true, "oid": w[2], "xf": g["xf"], "motion": g.get("motion", 1), "cls": "CRigidObject"})
		elif w[0] == "obj" and w[1] == "move":
			var got := {}
			var results: Array = []
			var k := 2
			while k + 16 < w.size():
				var xf: Array = []
				for i in 16:
					xf.append(float(w[k + 1 + i]))
				if w[k] == BAD:
					results.append({"ok": false, "oid": w[k], "error": "class CStubThing is not cleared for live moves"})
				else:
					got[w[k]] = xf
					game[w[k]]["xf"] = xf
					results.append({"ok": true, "oid": w[k], "route": "rigid_static"})
				k += 17
			moves.append([Time.get_ticks_msec(), got])
			if w[w.size() - 1] == "any":
				any_moves.append(got)
			reply.merge({"n": results.size(), "results": results} if results.size() > 1 else results[0], true)
			reply["id"] = id
		_send(p["peer"], reply)

	func _send(peer: StreamPeerTCP, d: Dictionary) -> void:
		peer.put_data((JSON.stringify(d) + "\n").to_utf8_buffer())

	func last(oid: String) -> Array:
		for i in range(moves.size() - 1, -1, -1):
			if moves[i][1].has(oid):
				return moves[i][1][oid]
		return []

	func sent_count(oid: String) -> int:
		var n := 0
		for m: Array in moves:
			n += 1 if m[1].has(oid) else 0
		return n


static func xf_at(x: float, y: float, z: float) -> Array:
	return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, x, y, z, 1.0]


func _initialize() -> void:
	_run.call_deferred()


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/lm_test")
	DirAccess.make_dir_recursive_absolute(d.path_join("out"))
	return d


func near(a: Array, b: Array, eps: float = 0.01) -> bool:
	if a.size() != b.size():
		return false
	for i in a.size():
		if absf(float(a[i]) - float(b[i])) > eps:
			return false
	return true


func frames(n: int, link: GameLink) -> void:
	for i in n:
		stub.pump()
		link.poll()
		await process_frame


func until(cond: Callable, link: GameLink, ms: int = 4000) -> bool:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		stub.pump()
		link.poll()
		if cond.call():
			return true
		await process_frame
	return false


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	test_math()
	await test_live()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_math() -> void:
	print("matrices")
	var t := LiveObjects.xf_to_transform([0.0, 0, -1, 0, 0, 1, 0, 0, 1, 0, 0, 0, 5, 6, 7, 1])
	check(t.origin == Vector3(5, 6, 7) and t.basis.x.is_equal_approx(Vector3(0, 0, -1)), "16 floats -> Transform3D (rows = axes)")
	check(near(LiveObjects.transform_to_xf(t), [0.0, 0, -1, 0, 0, 1, 0, 0, 1, 0, 0, 0, 5, 6, 7, 1]), "and back")
	var line := LiveObjects.move_line([["0000000000b1", Transform3D(Basis(), Vector3(1, 2, 3)), "e"]])
	check(line.begins_with("obj move 0000000000b1 1.00000 0.00000") and line.ends_with("1.00000 2.00000 3.00000 1.00000"), line)
	# the rigid delta: a part 1 m east of its prop follows a 90 degree yaw about the prop's origin
	var e0 := Transform3D(Basis(), Vector3(10, 0, 0))
	var e1 := Transform3D(Basis(Vector3(0, 0, -1), Vector3(0, 1, 0), Vector3(1, 0, 0)), Vector3(10, 0, 0))
	var part := Transform3D(Basis(), Vector3(11, 0, 0))
	var w := e1 * e0.affine_inverse() * part
	check(w.origin.is_equal_approx(Vector3(10, 0, -1)), "a part follows its prop's yaw (+X -> -Z): %s" % w.origin)


func make_doc() -> Document:
	var d := Document.new()
	d.load_entity("layer", "L", "", {"name": "Island", "kind": "island", "origin": [100.0, 0.0]})
	d.load_entity("prop", "ent_box", "L", {"name": "box", "pos": [10.0, 0.0, 10.0], "yaw": 0})
	d.load_entity("prop", "ent_barrel", "L", {"name": "barrel", "pos": [20.0, 0.0, 10.0], "yaw": 0})
	d.load_entity("prop", "ent_new", "L", {"name": "new", "pos": [30.0, 0.0, 10.0], "yaw": 0})
	d.load_entity("prop", "ent_bad", "L", {"name": "bad", "pos": [40.0, 0.0, 10.0], "yaw": 0})
	d.load_entity("light", "ent_light", "L", {"name": "light_1", "pos": [50.0, 4.0, 10.0], "yaw": 0})
	d.load_entity("layer", "B", "", {"name": "Town", "kind": "island", "origin": [0.0, 0.0]})
	d.load_entity("building", "ent_house", "B", {"name": "house", "pos": [300.0, 0.0, 300.0], "yaw": 0})
	d.load_entity("static", "ent_arch", "ent_house", {"name": "arch", "pos": [5.0, 0.0, 0.0], "yaw": 0})
	d.load_entity("layer", "E", "", {"name": "Base edits", "kind": "base_edit", "origin": [0.0, 0.0]})
	d.load_entity("edit", "ent_edit_mdic", "E", {"name": "edit_shed", "pos": [700.0, 20.0, 700.0],
		"target": "locations/x/house:mdicfl:3", "op": "move", "offset": [0.0, 0.0, 0.0]})
	d.load_entity("edit", "ent_edit", "E", {"name": "edit_lamp", "pos": [500.0, 20.0, 600.0],
		"target": "locations/x/house:" + VANILLA, "op": "move", "offset": [0.0, 0.0, 0.0], "expect_class": "CRigidObject"})
	d.dirty = false
	return d


func write_objects() -> void:
	var f := FileAccess.open(ObjectsMap.path_in(_tmp()), FileAccess.WRITE)
	f.store_string(JSON.stringify({"format": "jc3-objects", "version": 1,
		"entities": {"ent_box": {"kind": "prop", "oid": BOX, "class": "CRigidObject", "pos": [110.0, 50.0, 10.0],
			# objects.json's real shape: a part's `nested` = the oids below it (a lamp head's lights); the part is sent, they are not
			"parts": [{"oid": PART, "class": "CRigidObject", "nested": [NESTED]}, {"oid": CON, "class": "CConstraint"}]},
			"ent_barrel": {"kind": "prop", "oid": BARREL, "class": "CRigidObject", "pos": [120.0, 50.0, 10.0]},
			"ent_bad": {"kind": "prop", "oid": BAD, "class": "CRigidObject", "pos": [140.0, 50.0, 10.0]},
			"ent_arch": {"kind": "static", "oid": "mdic:arch", "class": "MDIC", "pos": [305.0, 50.0, 300.0]},
			"ent_light": {"kind": "light", "oid": LIGHT, "class": "CDynamicLightObject", "pos": [150.0, 54.0, 10.0]}},
		"by_oid": {LIGHT: "ent_light", BOX: "ent_box", PART: "ent_box", CON: "ent_box", NESTED: "ent_box", BARREL: "ent_barrel", BAD: "ent_bad"}}))
	f.close()


func set_pos(d: Document, id: String, p: Array) -> void:
	d.execute(Commands.SetProperty.new(id, "pos", p))


func test_live() -> void:
	print("LiveObjects against the stub")
	stub = Stub.new()
	check(stub.start(), "stub listening")
	stub.game = {BOX: {"xf": xf_at(110, 50, 10)}, PART: {"xf": xf_at(111, 50, 10)}, CON: {"xf": xf_at(110, 50, 10)},
		NESTED: {"xf": xf_at(110, 51, 10)}, BARREL: {"xf": xf_at(120, 50, 10), "motion": 3}, BAD: {"xf": xf_at(140, 50, 10)},
		VANILLA: {"xf": [0.0, 0, -1, 0, 0, 1, 0, 0, 1, 0, 0, 0, 500, 20, 600, 1]}, LIGHT: {"xf": xf_at(150, 54, 10)}}
	var lf := _tmp().path_join("jc3mod_link.json")
	var f := FileAccess.open(lf, FileAccess.WRITE)
	f.store_string(JSON.stringify({"proto": 1, "port": stub.port, "token": TOKEN, "pid": 4242}))
	f.close()
	write_objects()
	var ctx := EditorContext.new()
	ctx.doc = make_doc()
	ctx.link = GameLink.new()
	ctx.link.link_file = lf
	ctx.link.retry_ms = 50
	root.add_child(ctx.link)
	ctx.project = {"build": _tmp()}
	var live := LiveObjects.new()
	root.add_child(live)
	live.setup(ctx)
	live.ground_y = func(_w: Vector2) -> float: return 50.0
	var said: Array = []
	live.message.connect(func(t: String) -> void: said.append(t))
	var d := ctx.doc
	check(await until(func() -> bool: return ctx.link.is_connected_to_game(), ctx.link), "connected")
	await frames(3, ctx.link)
	# a drag: 20 small steps inside one interaction
	d.begin_interaction("Move box")
	var t0 := Time.get_ticks_msec()
	for i in 20:
		set_pos(d, "ent_box", [10.0 + 0.5 * (i + 1), 0.0, 10.0])
		await frames(1, ctx.link)
	d.end_interaction()
	check(await until(func() -> bool: return near(stub.last(BOX), xf_at(120, 50, 10)), ctx.link), "the box ends at its new place (120 50 10)")
	var secs := maxf(0.2, (Time.get_ticks_msec() - t0) / 1000.0)
	check(stub.sent_count(BOX) >= 2 and stub.sent_count(BOX) <= ceili(secs * 31) + 1, "streamed while dragging, ≤ 30 Hz (%d lines in %.2f s)" % [
		stub.sent_count(BOX), secs])
	check(stub.gets.count(BOX) == 1 and near(stub.last(PART), xf_at(121, 50, 10)), "one obj get; the prefab part follows (121 50 10)")
	check(stub.sent_count(CON) == 0 and stub.sent_count(NESTED) == 0, "constraint and nested parts are not sent")
	# the location streams out and in again: the game has the built pose back; the check notices and moves it to the editor's pose
	live.verify_ms = 100
	var n_before := stub.sent_count(BOX)
	stub.game[BOX]["xf"] = xf_at(110, 50, 10)
	stub.game[PART]["xf"] = xf_at(111, 50, 10)
	check(await until(func() -> bool: return stub.sent_count(BOX) > n_before and near(stub.last(BOX), xf_at(120, 50, 10)), ctx.link),
		"reloaded by the game (built pose again): moved back to the editor's pose (120 50 10)")
	check(near(stub.last(PART), xf_at(121, 50, 10)), "its prefab part too (121 50 10)")
	var n_after := stub.sent_count(BOX)
	await frames(30, ctx.link)
	check(stub.sent_count(BOX) == n_after, "no further moves while the game agrees")
	live.verify_ms = LiveObjects.VERIFY_MS
	var one_line := false
	for m: Array in stub.moves:
		one_line = one_line or (m[1].has(BOX) and m[1].has(PART))
	check(one_line, "the prop and its part go in one batched line")
	# yaw 90: the part swings about the prop's origin
	var n0 := stub.moves.size()
	d.execute(Commands.SetProperty.new("ent_box", "yaw", 90))
	check(await until(func() -> bool: return stub.moves.size() > n0, ctx.link), "a yaw change outside a drag is sent")
	var bx := stub.last(BOX)
	check(near(bx.slice(0, 3), [0.0, 0.0, -1.0]) and near(bx.slice(12, 15), [120.0, 50.0, 10.0]), "box turned (+X -> -Z): %s" % str(bx))
	check(near(stub.last(PART).slice(12, 15), [120.0, 50.0, 9.0]), "part swung to (120 50 9): %s" % str(stub.last(PART).slice(12, 15)))
	# not built yet
	said.clear()
	set_pos(d, "ent_new", [31.0, 0.0, 10.0])
	await frames(5, ctx.link)
	check(said.size() == 1 and str(said[0]).find("not in the game yet") >= 0, "an entity added since the build: a hint, nothing sent")
	# buildings and static pieces: never live; said once, a "not live" badge, nothing sent
	said.clear()
	var lines0 := stub.moves.size()
	set_pos(d, "ent_house", [301.0, 0.0, 300.0])
	await frames(5, ctx.link)
	set_pos(d, "ent_arch", [6.0, 0.0, 0.0])
	d.execute(Commands.SetProperty.new("ent_edit_mdic", "offset", [0.0, 0.0, 2.0]))
	await frames(5, ctx.link)
	check(said.size() == 1 and str(said[0]).contains("after ▶ Play"), "a building / static / vanilla static edit: said once (%s)" % str(said))
	check(live.not_live.has("ent_house") and live.not_live.has("ent_arch") and live.not_live.has("ent_edit_mdic") and
		not live.not_live.has("ent_box"), "... badge on the house, the arch and the static edit, not on props")
	check(stub.moves.size() == lines0, "... nothing sent to the game")
	# LM2: a light moves live only once its class is cleared for `any`
	n0 = stub.moves.size()
	check(live.cleared_any.has("CEffectPointEmitter") and live.cleared_any.has("CDynamicLightObject") and
		live.cleared_any.has("CStaticDecalObject"), "g-dll: lights, decals and effect emitters are cleared for live moves by default")
	live.cleared_any = []  # the gate itself (lights are cleared by default since LM2c)
	set_pos(d, "ent_light", [51.0, 4.0, 10.0])
	await frames(8, ctx.link)
	check(stub.sent_count(LIGHT) == 0, "a light (class not cleared yet): not sent")
	live.cleared_any = ["CDynamicLightObject"]
	set_pos(d, "ent_light", [52.0, 4.0, 10.0])
	check(await until(func() -> bool: return stub.any_moves.any(func(g: Dictionary) -> bool: return g.has(LIGHT)), ctx.link),
		"cleared: the light moves live, its line ends in `any`")
	check(near(stub.last(LIGHT).slice(12, 15), [152.0, 54.0, 10.0]), "... to its new place (152 54 10): %s" % str(stub.last(LIGHT).slice(12, 15)))
	# refused by the game: said once, not sent again
	said.clear()
	set_pos(d, "ent_bad", [41.0, 0.0, 10.0])
	await frames(10, ctx.link)
	set_pos(d, "ent_bad", [42.0, 0.0, 10.0])
	await frames(10, ctx.link)
	check(said.size() == 1 and str(said[0]).find("not cleared") >= 0, "a refused class: said once (%s)" % str(said))
	# the parent layer moves: the box follows
	n0 = stub.moves.size()
	d.execute(Commands.SetProperty.new("L", "origin", [105.0, 0.0]))
	check(await until(func() -> bool: return stub.moves.size() > n0 and near(stub.last(BOX).slice(12, 15), [125.0, 50.0, 10.0]), ctx.link),
		"moving the layer moves its props (125 50 10)")
	# undo: back live
	d.undo(d.scope_of("L"))
	check(await until(func() -> bool: return near(stub.last(BOX).slice(12, 15), [120.0, 50.0, 10.0]), ctx.link), "undo moves it back live")
	# a dynamic barrel: nothing while dragging, the final pose on release
	n0 = stub.sent_count(BARREL)
	d.begin_interaction("Move barrel")
	for i in 5:
		set_pos(d, "ent_barrel", [20.0 + i + 1, 0.0, 10.0])
		await frames(2, ctx.link)
	await frames(10, ctx.link)
	check(stub.sent_count(BARREL) == n0, "dynamic prop: not moved while dragging (it would fall)")
	d.end_interaction()
	check(await until(func() -> bool: return near(stub.last(BARREL).slice(12, 15), [125.0, 50.0, 10.0]), ctx.link),
		"dynamic prop: moved once on release (125 50 10)")
	# an edit of a vanilla object: its target moves to pos + offset, its own rotation kept
	d.execute(Commands.SetProperty.new("ent_edit", "offset", [0.0, 0.0, 6.0]))
	check(await until(func() -> bool: return near(stub.last(VANILLA).slice(12, 15), [500.0, 20.0, 606.0]), ctx.link),
		"edit offset (0 0 6) moves the vanilla target live")
	check(near(stub.last(VANILLA).slice(0, 3), [0.0, 0.0, -1.0]), "... keeping the object's own rotation")
	# not loaded in the game yet (far from the player): asked again later, moved once it streams in
	var far_oid := "0000000000f1"
	stub.game.erase(far_oid)
	live.not_loaded_retry_ms = 300
	ctx.objects.entities["ent_far"] = {"kind": "prop", "oid": far_oid, "class": "CRigidObject", "pos": [150.0, 50.0, 10.0]}
	ctx.objects.by_oid[far_oid] = "ent_far"
	d.load_entity("prop", "ent_far", "L", {"name": "far", "pos": [50.0, 0.0, 10.0], "yaw": 0})
	set_pos(d, "ent_far", [51.0, 0.0, 10.0])
	check(await until(func() -> bool: return stub.gets.count(far_oid) == 1, ctx.link), "far object: obj get -> not found")
	await frames(3, ctx.link)
	check(stub.sent_count(far_oid) == 0, "... nothing sent while it is not loaded")
	stub.game[far_oid] = {"xf": xf_at(150, 50, 10)}  # the area streamed in
	check(await until(func() -> bool: return stub.gets.count(far_oid) == 2, ctx.link, 3000), "asked again after the retry time")
	check(await until(func() -> bool: return near(stub.last(far_oid).slice(12, 15), [151.0, 50.0, 10.0]), ctx.link),
		"... and moved to the editor's pose (151 50 10) without another edit")
	# Live move off: nothing goes out
	live.set_enabled(false)
	n0 = stub.moves.size()
	set_pos(d, "ent_box", [12.0, 0.0, 10.0])
	await frames(10, ctx.link)
	check(stub.moves.size() == n0, "Live move off: nothing sent")
	live.set_enabled(true)
	# reconnect: everything the game told us is asked again
	var gets0 := stub.gets.count(BOX)
	stub.kick()
	check(await until(func() -> bool: return not ctx.link.is_connected_to_game(), ctx.link), "link dropped")
	check(await until(func() -> bool: return ctx.link.is_connected_to_game(), ctx.link), "link back")
	set_pos(d, "ent_box", [13.0, 0.0, 10.0])
	check(await until(func() -> bool: return stub.gets.count(BOX) == gets0 + 1, ctx.link), "after a reconnect obj get is asked again")
	check(await until(func() -> bool: return near(stub.last(BOX).slice(12, 15), [113.0, 50.0, 10.0]), ctx.link),
		"and the box goes to the editor's pose (113 50 10; the game kept the live pose over the reconnect): %s" % str(
			stub.last(BOX).slice(12, 15)))
	check(live.moved_live.has("ent_box") and live.moved_live.has("ent_barrel"), "moved_live counts what Sync must keep")
	ctx.link.queue_free()
	live.queue_free()
