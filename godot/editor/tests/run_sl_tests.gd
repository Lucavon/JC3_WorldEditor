extends SceneTree
## SL tests: a built settlement / province / region border follows the editor live (core/live_settlements.gd `settle border`) against
## a stub link that answers like the DLL's settle_live. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_sl_tests.gd
## Exit code 0 = all passed. Writes only build/sl_test/.

const TOKEN := "sl-token"
const LOC := "locations/world_locations/jc3mod_test/test_house"

var fails := 0
var checks := 0
var stub: Stub
var said: Array = []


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
	var lines: Array = []
	var off := false  # answer like a DLL with [settle_live] enabled=0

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
			_send(p["peer"], {"ok": true, "proto": 1, "pid": 4244})
			return
		var id := int(line.substr(1, line.find(" ") - 1))
		var body := line.substr(line.find(" ") + 1)
		lines.append(body)
		var w := body.split(" ")
		var reply := {"ok": true, "id": id}
		if w[0] == "settle":
			if off:
				reply = {"ok": false, "id": id, "error": "settle_live disabled ([settle_live] enabled=1 in jc3mod.ini)"}
			elif w[2].begins_with("s:Far"):
				reply.merge({"record": {}, "warning": "the centre is now in province 'X' but the record stays in 'Y'"})
			else:
				reply.merge({"record": {"kind": w[2].substr(0, 1)}})
		elif w[0] == "house" and w[1] == "move":
			reply.merge({"loc": w[2], "loaded": 1, "parts": []})
		elif w[0] == "house" and w[1] == "locsync":
			reply.merge({"loc": w[2], "rows": [{"title": w[2], "pos": [0, 0, 0]}], "locpos": []})
		elif w[0] == "obj" and w[1] == "get":
			reply.merge({"found": false, "oid": w[2]})
		_send(p["peer"], reply)

	func _send(peer: StreamPeerTCP, d: Dictionary) -> void:
		peer.put_data((JSON.stringify(d) + "\n").to_utf8_buffer())


func _initialize() -> void:
	_run.call_deferred()


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/sl_test")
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
	test_lines()
	await test_live()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_lines() -> void:
	print("settle border lines")
	var pts := PackedVector2Array([Vector2(1, 2), Vector2(3.5, 4), Vector2(5, 6), Vector2(7, 8.25)])
	check(LiveSettlements.border_line("s", "g4_Outpost_Test", pts) == "settle border s:g4_Outpost_Test 1.000 2.000 3.500 4.000 5.000 6.000 7.000 8.250",
		"settle border KIND:NAME x z ...")
	check(LiveSettlements.escape("Vico Gamba") == "Vico%20Gamba" and LiveSettlements.escape("a%b") == "a%25b", "names as one token (%XX)")


func square(cx: float, cz: float, r: float) -> Array:
	return [[cx - r, 0.0, cz - r], [cx + r, 0.0, cz - r], [cx + r, 0.0, cz + r], [cx - r, 0.0, cz + r]]


func make_doc() -> Document:
	var d := Document.new()
	d.load_entity("layer", "B", "", {"name": "Town", "kind": "island", "origin": [1000.0, 2000.0]})
	d.load_entity("region", "ent_reg", "B", {"name": "Region_Isle", "pos": [0.0, 0.0, 0.0], "yaw": 0, "points": square(500, 500, 400),
		"province": "Province_Isle", "label": "Isle", "province_label": "Isle P"})
	d.load_entity("settlement", "ent_set", "ent_reg", {"name": "Outpost_Test", "pos": [300.0, 0.0, 300.0], "yaw": 0, "points": square(0, 0, 50),
		"label": "Test Outpost", "type": 13})
	d.load_entity("building", "ent_house", "ent_set", {"name": "test_house", "pos": [10.0, 0.0, 0.0], "yaw": 0})
	d.load_entity("settlement", "ent_new", "ent_reg", {"name": "New_One", "pos": [600.0, 0.0, 600.0], "yaw": 0, "points": square(0, 0, 40),
		"label": "New", "type": 0})
	d.load_entity("settlement", "ent_far", "ent_reg", {"name": "Far", "pos": [200.0, 0.0, 600.0], "yaw": 0, "points": square(0, 0, 30),
		"label": "Far", "type": 0})
	d.dirty = false
	return d


func write_objects() -> void:
	var f := FileAccess.open(ObjectsMap.path_in(_tmp()), FileAccess.WRITE)
	f.store_string(JSON.stringify({"format": "jc3-objects", "version": 1,
		"entities": {
			"ent_reg": {"kind": "region", "name": "Region_Isle", "step": "regions", "records": [["r", "g4_Region_Isle"], ["p", "g4_Province_Isle"]]},
			"ent_set": {"kind": "settlement", "name": "Outpost_Test", "step": "regions", "records": [["s", "g4_Outpost_Test"]]},
			"ent_far": {"kind": "settlement", "name": "Far", "step": "regions", "records": [["s", "Far one"]]},
			"ent_house": {"kind": "building", "name": "test_house", "location": LOC, "objects": [],
				"xf": [1.0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 1310.0, 50.0, 2300.0, 1]}},
		"locations": {LOC: {"entities": ["ent_house"]}}, "by_oid": {}}))
	f.close()


func settle_lines(prefix: String) -> Array:
	return stub.lines.filter(func(l: String) -> bool: return l.begins_with(prefix))


func floats_of(line: String, skip: int) -> Array:
	var out: Array = []
	var w := line.split(" ")
	for i in range(skip, w.size()):
		out.append(float(w[i]))
	return out


func test_live() -> void:
	print("borders against the stub")
	stub = Stub.new()
	check(stub.start(), "stub listening")
	var lf := _tmp().path_join("jc3mod_link.json")
	var f := FileAccess.open(lf, FileAccess.WRITE)
	f.store_string(JSON.stringify({"proto": 1, "port": stub.port, "token": TOKEN, "pid": 4244}))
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
	live.message.connect(func(t: String) -> void: said.append(t))
	var d := ctx.doc
	check(await until(func() -> bool: return ctx.link.is_connected_to_game(), ctx.link), "connected")
	await frames(3, ctx.link)
	check(live.settlements != null and live.settlements.records_of("ent_set") == [["s", "g4_Outpost_Test"]], "records from objects.json")
	# a drag of the settlement: 10 steps of 2 m east
	d.begin_interaction("Move Outpost_Test")
	for i in 10:
		d.execute(Commands.SetProperty.new("ent_set", "pos", [300.0 + 2 * (i + 1), 0.0, 300.0]))
		await frames(1, ctx.link)
	d.end_interaction()
	var want_x := 1000.0 + 320.0 - 50.0
	check(await until(func() -> bool: return not settle_lines("settle border s:g4_Outpost_Test ").is_empty() and \
		is_equal_approx(float(floats_of(settle_lines("settle border s:g4_Outpost_Test ")[-1], 3)[0]), want_x), ctx.link),
		"the last settle border has the moved world corner (x %.0f)" % want_x)
	var last: Array = floats_of(settle_lines("settle border s:g4_Outpost_Test ")[-1], 3)
	check(last.size() == 8 and is_equal_approx(float(last[1]), 2000.0 + 300.0 - 50.0) and is_equal_approx(float(last[2]), want_x + 100.0),
		"4 corners in world X/Z (layer origin + region + settlement + point)")
	check(settle_lines("settle border s:g4_Outpost_Test ").size() <= 10, "latest wins: %d lines for 10 steps" % settle_lines("settle border s:").size())
	check(await until(func() -> bool: return not settle_lines("house move " + LOC).is_empty(), ctx.link), "its child house moves with it (house move)")
	check(settle_lines("house locsync").is_empty(), "a 20 m drag keeps the index row (< 25 m)")
	d.begin_interaction("Move Outpost_Test far")
	d.execute(Commands.SetProperty.new("ent_set", "pos", [420.0, 0.0, 300.0]))
	await frames(2, ctx.link)
	d.end_interaction()
	check(await until(func() -> bool: return stub.lines.has("house locsync " + LOC), ctx.link), "a 120 m drop: house locsync for the child house (B6)")
	var nls := settle_lines("house locsync").size()
	d.begin_interaction("Nudge")
	d.execute(Commands.SetProperty.new("ent_set", "pos", [425.0, 0.0, 300.0]))
	d.end_interaction()
	await frames(6, ctx.link)
	check(settle_lines("house locsync").size() == nls, "a 5 m nudge after it: no new locsync")
	d.begin_interaction("Back")
	d.execute(Commands.SetProperty.new("ent_set", "pos", [320.0, 0.0, 300.0]))
	d.end_interaction()
	check(await until(func() -> bool: return settle_lines("house locsync").size() == nls + 1, ctx.link), "moved back: locsync again (the row returns)")
	check(said.any(func(t: String) -> bool: return t.contains("border live")), "status: border live")
	# a region vertex: both records of a region with its own province
	var pts: Array = d.get_entity("ent_reg").props["points"].duplicate(true)
	pts[0] = [80.0, 0.0, 100.0]
	d.execute(Commands.SetProperty.new("ent_reg", "points", pts))
	check(await until(func() -> bool: return not settle_lines("settle border r:g4_Region_Isle 1080.000 2100.000").is_empty() and \
		not settle_lines("settle border p:g4_Province_Isle 1080.000 2100.000").is_empty(), ctx.link), "a region vertex: its region and own province records")
	check(await until(func() -> bool: return not settle_lines("settle border s:g4_Outpost_Test ").is_empty(), ctx.link), "(its settlements re-sent too: children)")
	# a settlement the build does not have yet
	var n0 := stub.lines.size()
	d.execute(Commands.SetProperty.new("ent_new", "pos", [610.0, 0.0, 600.0]))
	await frames(12, ctx.link)
	check(settle_lines("settle border s:New").is_empty(), "an unbuilt settlement sends nothing")
	check(said.any(func(t: String) -> bool: return t.contains("not in the game yet")), "and says Sync adds it")
	# a name with a space, and the DLL's warning (centre left its province)
	d.execute(Commands.SetProperty.new("ent_far", "pos", [205.0, 0.0, 600.0]))
	check(await until(func() -> bool: return not settle_lines("settle border s:Far%20one ").is_empty(), ctx.link), "record name escaped (Far%20one)")
	check(await until(func() -> bool: return said.any(func(t: String) -> bool: return t.contains("record stays in")), ctx.link), "the DLL's warning reaches the status bar")
	# a game whose DLL has the gate off
	stub.off = true
	d.execute(Commands.SetProperty.new("ent_set", "pos", [330.0, 0.0, 300.0]))
	check(await until(func() -> bool: return said.any(func(t: String) -> bool: return t.contains("[settle_live] enabled=1")), ctx.link), "gate off: says how to enable it")
	stub.off = false
	# Live move off: nothing is sent
	live.set_enabled(false)
	n0 = stub.lines.size()
	d.execute(Commands.SetProperty.new("ent_set", "pos", [340.0, 0.0, 300.0]))
	await frames(12, ctx.link)
	check(settle_lines("settle border").size() == settle_lines("settle border").size() and stub.lines.size() == n0, "Live move off: no line")
	live.set_enabled(true)
	await test_vanilla(ctx)


## SL vanilla settlements: the layer's data, a drag's entity (VanillaSettlementLayer.edit_settlement), live without a build.
func test_vanilla(ctx: EditorContext) -> void:
	print("vanilla settlements")
	var places := _tmp().path_join("places.json")
	var f := FileAccess.open(places, FileAccess.WRITE)
	f.store_string(JSON.stringify({"settlements": [
		{"name": "Cima Leon: Centcom", "type": 14, "invisible": 0, "x": 1500.0, "z": 2500.0, "dlc": "", "id": "50862bf513b50000",
			"border": [1400.0, 2400.0, 1600.0, 2400.0, 1600.0, 2600.0, 1400.0, 2600.0]},
		{"name": "Tiny", "type": 0, "invisible": 0, "x": 0.0, "z": 0.0, "dlc": "", "border": [0.0, 0.0, 1.0, 0.0, 1.0]}],
		"provinces": [], "regions": []}))
	f.close()
	var layer := VanillaSettlementLayer.new(ctx)
	layer.path = places
	check(layer.settlements().size() == 1 and str(layer.settlements()[0]["name"]) == "Cima Leon: Centcom", "places.json: settlements with a border")
	check(VanillaSettlementLayer.entity_name("Cima Leon: Centcom") == "v_Cima_Leon_Centcom", "entity name from the record name")
	var d := ctx.doc
	var eid := VanillaSettlementLayer.edit_settlement(d, layer.settlements()[0])
	check(eid != "" and d.layer_of(eid) == "B" and str(d.get_entity(eid).props["vanilla"]) == "Cima Leon: Centcom", "edit entity in the island layer")
	var w := Curves.world_points(d, eid)
	check(w.size() == 4 and w[0].is_equal_approx(Vector2(1400, 2400)) and w[2].is_equal_approx(Vector2(1600, 2600)), "its world border = the vanilla one")
	check(VanillaSettlementLayer.edit_settlement(d, layer.settlements()[0]) == eid, "a second drag reuses it")
	check(layer.edited(d).has("Cima Leon: Centcom"), "edited ones are not drawn by the layer any more")
	var live: LiveObjects = root.get_children().filter(func(n: Node) -> bool: return n is LiveObjects)[0]
	check(live.settlements.records_of(eid) == [["s", "Cima Leon: Centcom"]], "records: the vanilla name, no build needed")
	var p0: Array = d.get_entity(eid).props["pos"]
	d.execute(Commands.SetProperty.new(eid, "pos", [float(p0[0]) + 25.0, 0.0, float(p0[2])]))
	check(await until(func() -> bool: return not settle_lines("settle border s:Cima%20Leon:%20Centcom 1425.000 2400.000").is_empty(), ctx.link),
		"moved 25 m: settle border with the vanilla name")
	d.execute(Commands.SetProperty.new(eid, "remove", true))
	check(await until(func() -> bool: return stub.lines.has("settle drop s:Cima%20Leon:%20Centcom"), ctx.link), "remove: settle drop")
	d.execute(Commands.SetProperty.new(eid, "remove", false))
	check(await until(func() -> bool: return settle_lines("settle border s:Cima%20Leon").size() >= 2, ctx.link), "remove off: its border again")
	d.execute(Commands.RemoveEntity.new(eid))
	check(await until(func() -> bool: return stub.lines.has("settle restore s:Cima%20Leon:%20Centcom"), ctx.link), "deleted: settle restore (vanilla back)")
	await test_location_edit(ctx)


## SL-B3: an edit of a whole vanilla location: made from the vanilla box, moved live with `house move <loc> F M` (D = the builder's
## placement about the pivot).
func test_location_edit(ctx: EditorContext) -> void:
	print("whole vanilla location")
	const VLOC := "locations/world_locations/51x49/51x49_house"
	var d := ctx.doc
	check(VanillaEdits.is_location_target(VLOC) and not VanillaEdits.is_location_target(VLOC + ":ec42983c279a"), "a location target has no :oid")
	var r := VanillaEdits.create_location_edit(d, VLOC, Vector3(9900, 1100, 9100))
	var eid: String = r["edit"]
	check(not r["reused"] and d.get_entity(eid).kind == "edit" and str(d.get_entity(eid).props["target"]) == VLOC and 		d.get_entity(eid).props["expect_position"] == [9900.0, 1100.0, 9100.0], "the edit: target = the location, pivot in expect_position")
	check(bool(VanillaEdits.create_location_edit(d, VLOC, Vector3.ZERO)["reused"]), "a second one is the same edit")
	var line := LiveObjects.location_edit_line(VLOC, [9900.0, 1100.0, 9100.0], [10.0, 0.0, -5.0], 90.0)
	var w := line.split(" ")
	var f: Array = []
	var m: Array = []
	for i in 16:
		f.append(float(w[3 + i]))
		m.append(float(w[19 + i]))
	var dd := LiveObjects.xf_to_transform(f).affine_inverse() * LiveObjects.xf_to_transform(m)
	check(w[2] == VLOC and dd.basis.x.is_equal_approx(Vector3(0, 0, -1)), "turn 90: +X goes to -Z (placement's convention)")
	var apply := LiveObjects.xf_to_transform(m) * LiveObjects.xf_to_transform(f).affine_inverse()  # the DLL's row-vector p x F^-1 x M
	check((apply * Vector3(9900, 1100, 9100)).is_equal_approx(Vector3(9910, 1100, 9095)) and 		(apply * Vector3(9901, 1100, 9100)).is_equal_approx(Vector3(9910, 1100, 9094)), "the pivot lands at pivot + offset, turned about it")
	stub.lines.clear()
	d.execute(Commands.SetProperty.new(eid, "offset", [12.0, 0.0, 0.0]))
	check(await until(func() -> bool: return not settle_lines("house move " + VLOC + " ").is_empty(), ctx.link), "an offset change: house move <loc> live")
