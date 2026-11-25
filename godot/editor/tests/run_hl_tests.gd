extends SceneTree
## HL-2 tests: a built building moves live as ONE thing (core/live_objects.gd `house move`, core/game_selection.gd `<loc>#house` items)
## against a stub link that answers like the DLL's house_live. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_hl_tests.gd
## Exit code 0 = all passed. Writes only build/hl_test/.

const TOKEN := "hl-token"
const LOC := "locations/world_locations/jc3mod_test/test_house"
const LOC2 := "locations/world_locations/jc3mod_test/test_house_xf"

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
	var houses: Array = []  # [loc, F 16, M 16] per `house move`
	var lines: Array = []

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
			_send(p["peer"], {"ok": true, "proto": 1, "pid": 4243})
			return
		var id := int(line.substr(1, line.find(" ") - 1))
		var body := line.substr(line.find(" ") + 1)
		lines.append(body)
		var w := body.split(" ")
		var reply := {"ok": true, "id": id}
		if w[0] == "house" and w[1] == "move" and w.size() == 3 + 32:
			var f: Array = []
			var m: Array = []
			for i in 16:
				f.append(float(w[3 + i]))
				m.append(float(w[19 + i]))
			houses.append([w[2], f, m])
			reply.merge({"loc": w[2], "loaded": 2, "parts": []})
		elif w[0] == "world" and w[1] == "locadd":
			reply.merge({"lines": ["world_reload: locadd stub"]})
		elif w[0] == "obj" and w[1] == "get":
			reply.merge({"found": false, "oid": w[2]})
		_send(p["peer"], reply)

	func _send(peer: StreamPeerTCP, d: Dictionary) -> void:
		peer.put_data((JSON.stringify(d) + "\n").to_utf8_buffer())


func _initialize() -> void:
	_run.call_deferred()


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/hl_test")
	DirAccess.make_dir_recursive_absolute(d.path_join("out"))
	return d


func until(cond: Callable, link: GameLink, ms: int = 4000) -> bool:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		stub.pump()
		link.poll()
		if cond.call():
			return true
		await process_frame
	return false


func frames(n: int, link: GameLink) -> void:
	for i in n:
		stub.pump()
		link.poll()
		await process_frame


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	test_ids()
	await test_live()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_ids() -> void:
	print("ids and lines")
	check(GameSelection.static_id({"kind": "building", "location": LOC}) == LOC + "#house", "a built building's game id is <loc>#house")
	check(GameSelection.static_id({"kind": "static", "location": "x", "target": "x:mdicfl:3", "index": 3}) == "x#fl3", "a static piece keeps its MDIC id")
	var line := LiveObjects.house_line(LOC, Transform3D(Basis(), Vector3(1, 2, 3)), Transform3D(Basis(), Vector3(4, 5, 6)))
	var hu := ModelCatalog.house_units()
	if hu.is_empty():
		print("  skip: no house library for the palette check")
	else:
		var pre := ModelCatalog.preset_of("building", hu[0])
		check(str(pre.get("unit", "")) == str(hu[0]["v"]) and str(pre.get("_name", "")) == str(hu[0]["v"]) and str(hu[0]["cat"]).begins_with("House library"),
			"Add > Building lists the house library (%d units, preset {unit})" % hu.size())
		check(ModelCatalog.entries("building").size() >= hu.size(), "library units come first in the building list")
	check(line.begins_with("house move " + LOC + " 1.00000") and line.ends_with("4.00000 5.00000 6.00000 1.00000") and line.split(" ").size() == 35,
		"house move LOC F16 M16")


func make_doc() -> Document:
	var d := Document.new()
	d.load_entity("layer", "B", "", {"name": "Town", "kind": "island", "origin": [1000.0, 2000.0]})
	d.load_entity("building", "ent_house", "B", {"name": "test_house", "pos": [300.0, 0.0, 300.0], "yaw": 0})
	d.load_entity("building", "ent_house_xf", "B", {"name": "test_house_xf", "pos": [400.0, 0.0, 300.0], "yaw": 0})
	d.load_entity("building", "ent_new", "B", {"name": "new_house", "pos": [500.0, 0.0, 300.0], "yaw": 0,
		"unit": "rural_building_side_a_roof_01_714b35"})
	d.dirty = false
	return d


func write_objects() -> void:
	var f := FileAccess.open(ObjectsMap.path_in(_tmp()), FileAccess.WRITE)
	f.store_string(JSON.stringify({"format": "jc3-objects", "version": 1,
		"entities": {"ent_house": {"kind": "building", "name": "test_house", "location": LOC, "objects": []},
			# HL-4: the builder writes the frame the building was built at
			"ent_house_xf": {"kind": "building", "name": "test_house_xf", "location": LOC2, "objects": [],
				"xf": [1.0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 1390.0, 50.0, 2300.0, 1]}},
		"locations": {LOC: {"entities": ["ent_house"]}, LOC2: {"entities": ["ent_house_xf"]}}, "by_oid": {}}))
	f.close()


static func rel(f: Array, m: Array) -> Transform3D:
	return LiveObjects.xf_to_transform(f).affine_inverse() * LiveObjects.xf_to_transform(m)


func test_live() -> void:
	print("house moves against the stub")
	stub = Stub.new()
	check(stub.start(), "stub listening")
	var lf := _tmp().path_join("jc3mod_link.json")
	var f := FileAccess.open(lf, FileAccess.WRITE)
	f.store_string(JSON.stringify({"proto": 1, "port": stub.port, "token": TOKEN, "pid": 4243}))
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
	var d := ctx.doc
	check(await until(func() -> bool: return ctx.link.is_connected_to_game(), ctx.link), "connected")
	await frames(3, ctx.link)
	check(live.house_location("ent_house") == LOC, "house_location from objects.json")
	var f0 := live.house_frame("ent_house")
	check(f0.origin.is_equal_approx(Vector3(1300, 50, 2300)), "frame at first sight = the built pose: %s" % f0.origin)
	# a drag of 10 steps, 1 m each, then a 90 degree turn
	d.begin_interaction("Move house")
	for i in 10:
		d.execute(Commands.SetProperty.new("ent_house", "pos", [300.0 + (i + 1), 0.0, 300.0]))
		await frames(1, ctx.link)
	d.end_interaction()
	check(await until(func() -> bool: return not stub.houses.is_empty() and float(stub.houses[-1][2][12]) > 1309.9, ctx.link),
		"the last house move has M at x 1310")
	var h: Array = stub.houses[-1]
	check(h[0] == LOC, "house move names the location title")
	var r := rel(h[1], h[2])
	check(r.origin.is_equal_approx(Vector3(10, 0, 0)) and r.basis.is_equal_approx(Basis()), "D = F^-1 M = 10 m east: %s" % r.origin)
	check(stub.houses.size() <= 11, "latest wins: %d lines for 10 steps" % stub.houses.size())
	check(not live.not_live.has("ent_house") and live.moved_live.has("ent_house"), "no 'not live' badge, counted as moved live")
	d.execute(Commands.SetProperty.new("ent_house", "yaw", 90.0))
	check(await until(func() -> bool: return absf(rel(stub.houses[-1][1], stub.houses[-1][2]).basis.x.y) < 0.01 and \
		absf(rel(stub.houses[-1][1], stub.houses[-1][2]).basis.x.x) < 0.01, ctx.link), "a yaw turns the house (rotation in D)")
	# objects.json xf wins over first sight
	d.execute(Commands.SetProperty.new("ent_house_xf", "pos", [405.0, 0.0, 300.0]))
	check(await until(func() -> bool: return stub.houses.any(func(x: Array) -> bool: return x[0] == LOC2), ctx.link), "second house sent")
	var h2: Array = stub.houses.filter(func(x: Array) -> bool: return x[0] == LOC2)[-1]
	check(float(h2[1][12]) == 1390.0 and rel(h2[1], h2[2]).origin.is_equal_approx(Vector3(15, 0, 0)),
		"F from objects.json xf (built at x 1390): D = 15 m east")
	# the game selection maps a click on a building's wall to the building, and selects it as <loc>#house
	var gs := GameSelection.new()
	gs.ctx = ctx
	gs.live = live
	check(gs.entity_of_oid(LOC + "#fl3") == "ent_house", "a click on a wall piece (#fl3) selects its building")
	check(gs.entity_of_oid(LOC + "#house") == "ent_house", "the house id maps back to the entity (xf events)")
	var tg := gs.targets("ent_house")
	check(tg.size() == 1 and tg[0][0] == LOC + "#house" and tg[0][1] == GameSelection.STATIC, "targets: one static item <loc>#house")
	gs.send_static_xf("ent_house", LOC + "#house")
	check(await until(func() -> bool: return stub.lines.any(func(l: String) -> bool: return l.begins_with("house frame " + LOC + " ")), ctx.link),
		"selecting a house sends its build frame first (house frame)")
	gs.release()
	await test_live_add(ctx, live)


## HL-5: a library house that is not built yet: written at its pose, added with `world locadd`, then moved with `house move`.
func test_live_add(ctx: EditorContext, live: LiveObjects) -> void:
	print("live add of a library house")
	if not FileAccess.file_exists(BuildRunner.workspace().path_join("build/house_lib/units/rural_building_side_a_roof_01_714b35.json")):
		print("  skip: no house library (python tools/re/house_lib.py export)")
		return
	var dz := _tmp().path_join("dropzone")
	DirAccess.make_dir_recursive_absolute(dz)
	live.houses.dropzone = dz
	var d := ctx.doc
	check(live.houses.wants("ent_new") and not live.houses.wants("ent_house"), "wants: a unit building the build does not have")
	d.execute(Commands.SetProperty.new("ent_new", "pos", [501.0, 0.0, 300.0]))
	check(await until(func() -> bool: return stub.lines.any(func(l: String) -> bool: return l.begins_with("world locadd ")), ctx.link, 60000),
		"written and added: world locadd <file>")
	var add_line: String = stub.lines.filter(func(l: String) -> bool: return l.begins_with("world locadd "))[0]
	var file := add_line.trim_prefix("world locadd ")
	check(FileAccess.file_exists(file) and FileAccess.file_exists(dz.path_join("locations/world_locations/jc3mod_live/%s.nl" % live.houses.houses["ent_new"]["name"])),
		"the location + its index row in the dropzone")
	check(await until(func() -> bool: return live.houses.houses.get("ent_new", {}).get("state", "") == "added", ctx.link), "state added")
	var title: String = live.houses.houses["ent_new"]["title"]
	d.execute(Commands.SetProperty.new("ent_new", "pos", [508.0, 0.0, 300.0]))
	check(await until(func() -> bool: return stub.houses.any(func(x: Array) -> bool: return x[0] == title and 		rel(x[1], x[2]).origin.is_equal_approx(Vector3(7, 0, 0))), ctx.link), "then moved live: house move %s, D = 7 m east" % title)
	d.execute(Commands.SetProperty.new("ent_new", "unit", "rural_building_side_f_5e4092"))
	check(await until(func() -> bool: return stub.lines.any(func(l: String) -> bool: return l == "world locenable %s 0" % title), ctx.link),
		"another unit: the old live row is disabled")
	check(await until(func() -> bool: return live.houses.adds == 2, ctx.link), "and the new unit is added")
