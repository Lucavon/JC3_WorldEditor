extends SceneTree
## PK / VE first slice tests: pick reply -> select / edit vanilla object / static fallback / centre (core/vanilla_edits.gd),
## the edit + "Base edits" layer as one undo step, objects.json lookup (core/objects_map.gd), and GamePick (ui/game_pick.gd)
## end to end against a stub link server (pick + obj get replies shaped like mod/tests/d1_stub.h). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_pk_tests.gd
## Exit code 0 = all passed. Writes only build/pk_test/. The statics checks read the vanilla index (build/cache/vanilla_index,
## made by tools/editor/vanilla_index.py tiles) and are skipped without it.

const TOKEN := "pk-token"
const OWN_OID := "63c509f58e48"
const LAMP_OID := "22c44c0a93ed"
const LAMP_LOC := "locations/world_locations/51x49/51x49_house"
const LAMP_POS := [9890.3604, 1127.1055, 9140.376]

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


## A minimal game side: hello, then `pick` answers `next_pick`, `obj get` answers the lamp's matrix.
class Stub:
	extends RefCounted
	var server := TCPServer.new()
	var port := 0
	var peers: Array = []
	var next_pick: Dictionary = {}
	var lines: PackedStringArray = PackedStringArray()

	func start() -> bool:
		if server.listen(0, "127.0.0.1") != OK:
			return false
		port = server.get_local_port()
		return true

	func stop() -> void:
		for p in peers:
			p["peer"].disconnect_from_host()
		server.stop()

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
			while true:
				var nl: int = p["buf"].find(10)
				if nl < 0:
					break
				var line: String = p["buf"].slice(0, nl).get_string_from_utf8()
				p["buf"] = p["buf"].slice(nl + 1)
				_line(p, line)

	func _line(p: Dictionary, line: String) -> void:
		if not p["hello"]:
			p["hello"] = line.begins_with("hello " + TOKEN)
			_send(p["peer"], {"ok": true, "proto": 1, "pid": 4242})
			return
		var id := -1
		var body := line
		if line.begins_with("#"):
			id = int(line.substr(1, line.find(" ") - 1))
			body = line.substr(line.find(" ") + 1)
		lines.append(body)
		var reply := {"ok": true}
		if body.begins_with("pick"):
			reply = next_pick.duplicate(true)
		elif body.begins_with("obj get"):
			var xf := [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0] + LAMP_POS + [1.0]
			reply = {"ok": true, "found": true, "oid": body.get_slice(" ", 2), "cls": "CRigidObject", "loc": LAMP_LOC, "xf": xf}
		if id >= 0:
			reply["id"] = id
		_send(p["peer"], reply)

	func _send(peer: StreamPeerTCP, d: Dictionary) -> void:
		peer.put_data((JSON.stringify(d) + "\n").to_utf8_buffer())


## Stands in for the MapView.
class FakeView:
	extends RefCounted
	var framed := 0
	var focused := Rect2()

	func focus_rect(r: Rect2) -> void:
		focused = r

	func frame_selection() -> bool:
		framed += 1
		return true


func near3(a, b: Array, eps: float = 0.002) -> bool:
	return a is Array and a.size() == 3 and absf(float(a[0]) - b[0]) < eps and absf(float(a[1]) - b[1]) < eps and absf(float(a[2]) - b[2]) < eps


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	test_objects_map()
	test_resolve()
	test_statics()
	test_create_edit()
	test_save_added_layer()
	await test_game_pick()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/pk_test")
	DirAccess.make_dir_recursive_absolute(d.path_join("out"))
	return d


func write_objects_json() -> String:
	var p := ObjectsMap.path_in(_tmp())
	var f := FileAccess.open(p, FileAccess.WRITE)
	f.store_string(JSON.stringify({"format": "jc3-objects", "version": 1, "entities": {"ent_own": {"kind": "prop", "name": "container",
		"oid": OWN_OID}, "ent_church": {"kind": "building", "name": "church", "location": "locations/world_locations/jc3mod_island/church"}}, "by_oid": {OWN_OID.to_upper(): "ent_own", "aaaaaaaaaaaa": "ent_own"}}))
	f.close()
	return p


func make_doc() -> Document:
	var d := Document.new()
	d.load_entity("layer", "L", "", {"name": "Island", "kind": "island", "origin": [0.0, 0.0]})
	d.load_entity("prop", "ent_own", "L", {"name": "container", "pos": [10.0, 0.0, 10.0]})
	d.dirty = false
	return d


func pick_reply(kind: String, pos: Array, oid: String = "", loc: String = "", cls: String = "CRigidObject") -> Dictionary:
	var r := {"ok": true, "hit": true, "kind": kind, "pos": pos, "dist": 30.0}
	if oid != "":
		r["oid"] = oid
		r["loc"] = loc
		r["cls"] = cls
	return r


func test_objects_map() -> void:
	print("objects.json")
	var m := ObjectsMap.new()
	check(not m.load_file(_tmp().path_join("nothing/objects.json")) and m.entity_of(OWN_OID) == "", "missing file: empty map")
	var p := write_objects_json()
	check(m.load_file(p) and m.entity_of(OWN_OID) == "ent_own", "by_oid lookup (file keys any case)")
	check(m.entity_of(0x63c509f58e48) == "ent_own", "lookup by int oid")
	check(m.entity_of("AAAAAAAAAAAA") == "ent_own" and m.record("ent_own").get("name") == "container", "part oid -> its entity; record")
	check(m.refresh() and m.entity_of("123") == "", "refresh keeps it; unknown oid")


func test_resolve() -> void:
	print("resolve")
	var m := ObjectsMap.new()
	m.load_file(write_objects_json())
	var r := VanillaEdits.resolve(pick_reply("object", [1, 2, 3], OWN_OID, "locations/x/island_props"), m, null)
	check(r["action"] == "select" and r["entity"] == "ent_own", "our object -> select its entity")
	r = VanillaEdits.resolve(pick_reply("object", LAMP_POS, LAMP_OID, LAMP_LOC), m, null)
	check(r["action"] == "edit" and r["target"] == LAMP_LOC + ":" + LAMP_OID and r["target_kind"] == "object" and r["cls"] == "CRigidObject",
		"vanilla object -> edit with <loc>:<oid48>")
	r = VanillaEdits.resolve(pick_reply("object", [1, 2, 3], "0000000000aa", ""), m, null)
	check(r["action"] == "none" and str(r["message"]).find("no owner location") >= 0, "object without location and no index -> message")
	r = VanillaEdits.resolve(pick_reply("terrain", [100, 50, 200]), m, null)
	check(r["action"] == "centre" and r["pos"] == Vector3(100, 50, 200), "terrain -> centre")
	var own_static := pick_reply("static", [5, 50, 5])
	own_static["loc"] = "locations/world_locations/jc3mod_island/church"
	own_static["static_id"] = "locations/world_locations/jc3mod_island/church#fl5"
	r = VanillaEdits.resolve(own_static, m, null)
	check(r["action"] == "select" and r["entity"] == "ent_church", "a static of a location we built -> select our building (in-game 2026-10-27)")
	r = VanillaEdits.resolve(pick_reply("static", [100, 50, 200]), m, null)
	check(r["action"] == "none" and str(r["message"]).find("index not built") >= 0, "static without an index -> message")
	r = VanillaEdits.resolve({"ok": true, "hit": false}, m, null)
	check(r["action"] == "none" and str(r["message"]).begins_with("Pick: nothing"), "no hit -> message")
	r = VanillaEdits.resolve({"ok": false, "error": "timeout: pick"}, m, null)
	check(r["action"] == "none" and str(r["message"]).find("timeout") >= 0, "error -> message with the reason")
	r = VanillaEdits.resolve(pick_reply("object", [1, 2, 3], OWN_OID, "x"), null, null)
	check(r["action"] == "edit", "no build yet (no objects.json): even our object is treated as foreign")


func test_statics() -> void:
	print("statics fallback (vanilla index)")
	var vi := VanillaIndex.new()
	if not vi.load_manifest():
		print("  skip  no vanilla index (%s)" % vi.error)
		return
	# the 51x49 farm's far-shell wall instance 0, from the index itself
	var w := Vector2(LAMP_POS[0], LAMP_POS[2])
	for n: String in vi.tiles_in(Rect2(w - Vector2(60, 60), Vector2(120, 120))):
		vi.load_now(n)
	var wall := vi.find_id(LAMP_LOC, VanillaIndex.SRC_MDICFL, 0)
	check(not wall.is_empty(), "the farm wall mdicfl:0 is in the index")
	if wall.is_empty():
		return
	var p: Vector3 = wall["pos"]
	var r := VanillaEdits.resolve(pick_reply("static", [p.x + 1.0, p.y + 0.2, p.z + 1.0]), null, vi)
	var rec: Dictionary = r.get("record", {})
	check(r["action"] == "edit" and r["target_kind"] == "static" and str(r["target"]).find(":mdic") > 0 and
		Vector2(rec["pos"].x, rec["pos"].z).distance_to(Vector2(p.x + 1, p.z + 1)) <= VanillaEdits.STATIC_RADIUS,
		"static hit low on a wall without an id -> nearest static instance within 4 m (%s)" % r.get("target", ""))
	# in-game D1: the farm street lamp answered "static, no id" (a prefab part's body without an owner): 3 m up the pole it is
	# taken as the lamp prefab (a prop), not as the nearest building
	r = VanillaEdits.resolve(pick_reply("static", [LAMP_POS[0] + 0.3, LAMP_POS[1] + 3.0, LAMP_POS[2] - 0.2]), null, vi)
	rec = r.get("record", {})
	check(r["action"] == "edit" and r["target_kind"] == "object" and r["loc"] == LAMP_LOC and rec.get("category") == "prop" and
		str(r["target"]) == "%s:%s" % [LAMP_LOC, r["oid"]] and str(rec.get("model", "")).find("streetlight") >= 0,
		"static hit 3 m up the farm lamp's pole -> the lamp prefab part (%s, %s)" % [r.get("target", ""), rec.get("model", "")])
	var lamp_props := VanillaEdits.edit_props(make_doc(), "", r)
	check(lamp_props.get("linked") == true and lamp_props.get("expect_class") == "CRigidObject", "... edited with linked + class guard")
	r = VanillaEdits.resolve(pick_reply("terrain", [p.x + 0.3, p.y, p.z + 0.3]), null, vi)
	check(r["action"] == "edit" and r["target_kind"] == "static", "terrain at a static's foot (0.4 m) -> that static")
	r = VanillaEdits.resolve(pick_reply("terrain", [-16000.0, 1024.0, -16000.0]), null, vi)
	check(r["action"] == "centre", "terrain far from statics -> centre")
	var d := make_doc()
	var props := VanillaEdits.edit_props(d, "", r if r["action"] == "edit" else VanillaEdits.resolve(
		pick_reply("static", [p.x, p.y, p.z]), null, vi))
	check(props.has("expect_model") and props.has("expect_position") and not props.has("linked") and props["op"] == "move" and
		props.get("offset") == [0.0, 0.0, 0.0] and not props.has("position"),
		"static edit: offset 0 (changes nothing yet), expect_model + expect_position guards, linked left to the merger's default")
	r = VanillaEdits.resolve(pick_reply("object", LAMP_POS, LAMP_OID, ""), null, vi)
	check(r["action"] == "edit" and r["loc"] == LAMP_LOC, "object without loc: location found through the index")
	# what the editor writes, for tools/editor/test_ve.py (builder + merger side)
	var obj := VanillaEdits.edit_props(d, "", VanillaEdits.resolve(pick_reply("object", LAMP_POS, LAMP_OID, LAMP_LOC), null, vi),
		Vector3(LAMP_POS[0], LAMP_POS[1], LAMP_POS[2]))
	var f := FileAccess.open(_tmp().path_join("editor_edits.json"), FileAccess.WRITE)
	f.store_string(JSON.stringify({"object": obj, "static": props}))
	f.close()


func test_create_edit() -> void:
	print("create_edit: one undo step, layer on first use, reuse")
	var d := make_doc()
	var res := VanillaEdits.resolve(pick_reply("object", LAMP_POS, LAMP_OID, LAMP_LOC), null, null)
	var origin := Vector3(LAMP_POS[0], LAMP_POS[1], LAMP_POS[2])
	var r := VanillaEdits.create_edit(d, res, origin)
	var e: Entity = d.get_entity(r["edit"])
	check(r["created_layer"] and d.get_entity(r["layer"]).props.get("kind") == "base_edit" and
		d.get_entity(r["layer"]).props.get("name") == "Base edits", "the Base edits layer is created on first use")
	check(e.kind == "edit" and e.parent == r["layer"] and e.props["target"] == LAMP_LOC + ":" + LAMP_OID, "edit entity with the target")
	check(e.props["op"] == "move" and e.props.get("offset") == [0.0, 0.0, 0.0] and not e.props.has("position") and
		near3(e.props["pos"], LAMP_POS), "a fresh edit changes nothing: op move, offset 0; map pos = the object's origin %s" % str(e.props["pos"]))
	check(e.props.get("linked") == true and e.props.get("expect_class") == "CRigidObject", "linked + expect_class guard")
	check(e.props["name"] == "edit_51x49_house_22c44c", "a readable name: location + short id (%s)" % e.props["name"])
	check(d.can_undo("project") and d.dirty, "one undo step in the project scope")
	d.undo("project")
	check(not d.has_entity(r["edit"]) and not d.has_entity(r["layer"]), "undo removes the edit and the new layer")
	d.redo("project")
	check(d.has_entity(r["edit"]) and d.has_entity(r["layer"]), "redo brings both back")
	var again := VanillaEdits.create_edit(d, res, origin)
	check(again["reused"] and again["edit"] == r["edit"], "the same object again: the existing edit, no second one")
	var res2 := VanillaEdits.resolve(pick_reply("object", [1, 2, 3], "0123456789ab", LAMP_LOC), null, null)
	var r2 := VanillaEdits.create_edit(d, res2, null)
	check(not r2["created_layer"] and r2["layer"] == r["layer"] and d.can_undo(d.scope_of(r2["edit"])),
		"a second object goes into the same layer (its own undo step in the layer's scope)")
	check(near3(d.get_entity(r2["edit"]).props["pos"], [1.0, 2.0, 3.0]), "no origin and no index: the hit point is the map pos")
	var l2 := VanillaEdits.add_layer(d)
	check(d.get_entity(l2).props.get("kind") == "base_edit" and VanillaEdits.base_edit_layer(d) == r["layer"],
		"Add layer > Base edits adds one; edits keep going to the first")


func until(cond: Callable, link: GameLink, ms: int = 4000) -> bool:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		stub.pump()
		link.poll()
		if cond.call():
			return true
		await process_frame
	return false


func test_game_pick() -> void:
	print("GamePick against a stub link")
	stub = Stub.new()
	check(stub.start(), "stub listening")
	var lf := _tmp().path_join("jc3mod_link.json")
	var f := FileAccess.open(lf, FileAccess.WRITE)
	f.store_string(JSON.stringify({"proto": 1, "port": stub.port, "token": TOKEN, "pid": 4242}))
	f.close()
	write_objects_json()
	var ctx := EditorContext.new()
	ctx.doc = make_doc()
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.shortcuts = Shortcuts.new()
	ctx.link = GameLink.new()
	ctx.link.link_file = lf
	ctx.link.retry_ms = 50
	root.add_child(ctx.link)
	ctx.project = {"build": _tmp()}
	var view := FakeView.new()
	var gp := GamePick.new()
	root.add_child(gp)
	gp.setup(ctx, view)
	ctx.vanilla_index.dir = _tmp().path_join("no_index")  # no vanilla index here: objects resolve through the reply's loc
	check(ctx.shortcuts.has_action("game.pick") and ctx.shortcuts.first_key("game.pick") == "P", "key P registered (UI-8b: no button of its own)")
	check(not gp.pick(), "offline: pick refuses with a message")
	check(await until(func() -> bool: return ctx.link.is_connected_to_game(), ctx.link), "link connected to the stub")
	var got: Array = []
	gp.picked.connect(func(r: Dictionary) -> void: got.append(r))
	# our container
	stub.next_pick = pick_reply("object", [10, 1, 10], OWN_OID, "locations/x/island_props")
	check(gp.pick(), "pick sent")
	check(await until(func() -> bool: return got.size() == 1, ctx.link), "picked (own)")
	check(ctx.selection.primary == "ent_own" and view.framed == 1, "own object selected and framed")
	check(stub.lines[stub.lines.size() - 1] == "pick", "crosshair pick line")
	# a vanilla lamp: obj get for its origin, then the edit
	stub.next_pick = pick_reply("object", [9894.0, 1129.0, 9138.0], LAMP_OID, LAMP_LOC)
	gp.pick(0.25, 0.75, 17)
	check(await until(func() -> bool: return got.size() == 2, ctx.link), "picked (vanilla)")
	check("pick 0.2500 0.7500 @17" in stub.lines and ("obj get " + LAMP_OID) in stub.lines, "pick U V @SEQ, then obj get for the origin")
	var eid := str(got[1].get("edit", ""))
	check(eid != "" and ctx.selection.primary == eid and near3(ctx.doc.get_entity(eid).props["pos"], LAMP_POS),
		"edit created at the object's origin (obj get), selected")
	check(VanillaEdits.base_edit_layer(ctx.doc) != "" and got[1].get("created_layer") == true, "Base edits layer created")
	# the same lamp again: no second edit
	gp.pick()
	check(await until(func() -> bool: return got.size() == 3, ctx.link), "picked (again)")
	check(ctx.doc.ids_of_kind("edit").size() == 1 and ctx.selection.primary == eid, "picking it again selects the existing edit")
	# terrain
	stub.next_pick = pick_reply("terrain", [500.0, 30.0, 700.0])
	gp.pick()
	check(await until(func() -> bool: return got.size() == 4, ctx.link), "picked (terrain)")
	check(view.focused.get_center() == Vector2(500, 700), "terrain: the map centres there")
	# miss
	stub.next_pick = {"ok": true, "hit": false}
	gp.pick()
	check(await until(func() -> bool: return got.size() == 5, ctx.link), "picked (miss)")
	check(got[4]["action"] == "none", "miss: a message, nothing changes (%d edits)" % ctx.doc.ids_of_kind("edit").size())
	stub.stop()
	ctx.link.queue_free()
	gp.queue_free()


func write_min_project(dir: String) -> String:
	var p := dir.path_join("ve.jc3proj")
	if DirAccess.dir_exists_absolute(p):
		_rm_rf(p)
	DirAccess.make_dir_recursive_absolute(p.path_join("layers/island"))
	var put := func(f: String, d: Dictionary) -> void:
		var fa := FileAccess.open(p.path_join(f), FileAccess.WRITE)
		fa.store_string(JSON.stringify(d))
		fa.close()
	put.call("project.json", {"format": "jc3proj", "schema": 1, "name": "ve", "layers": ["island"], "build": {"out": "build/pk_test/ve_build"}})
	put.call("layers/island/layer.json", {"id": "lyr_island000001", "kind": "island", "name": "Island", "origin": [0, 0]})
	put.call("layers/island/entities.json", {"entities": [{"id": "ent_own", "kind": "prop", "name": "container", "parent": "lyr_island000001",
		"pos": [10, 0, 10], "props": {"asset": "x.lod"}}]})
	return p


func _rm_rf(d: String) -> void:
	for sub in DirAccess.get_directories_at(d):
		_rm_rf(d.path_join(sub))
	for f in DirAccess.get_files_at(d):
		DirAccess.remove_absolute(d.path_join(f))
	DirAccess.remove_absolute(d)


func test_save_added_layer() -> void:
	print("jc3proj_loader: a layer added in the editor saves; an undone add leaves the project loadable")
	var loader := JC3ProjLoader.new()
	var p := write_min_project(_tmp())
	var d := loader.load_project(p)
	check(d != null, "minimal project loads")
	var r := VanillaEdits.create_edit(d, VanillaEdits.resolve(pick_reply("object", LAMP_POS, LAMP_OID, LAMP_LOC), null, null),
		Vector3(LAMP_POS[0], LAMP_POS[1], LAMP_POS[2]))
	check(loader.save_project(d, p) == OK, "saved")
	var pj = JSON.parse_string(FileAccess.get_file_as_string(p.path_join("project.json")))
	check(pj["layers"] == ["island", "base_edits"] and FileAccess.file_exists(p.path_join("layers/base_edits/layer.json")),
		"project.json lists the new layer, its folder has layer.json (%s)" % str(pj["layers"]))
	check(d.meta["layer_dirs"].get(r["layer"]) == "base_edits", "meta.layer_dirs has it (TileStore saves its tiles there)")
	var d2 := loader.load_project(p)
	check(d2 != null and d2.has_entity(r["layer"]) and d2.has_entity(r["edit"]) and
		d2.get_entity(r["edit"]).props.get("target") == LAMP_LOC + ":" + LAMP_OID, "reloads with the layer and the edit")
	# undone add: nothing new in project.json, still loadable
	var p3 := write_min_project(_tmp().path_join("undo"))
	var d3 := loader.load_project(p3)
	VanillaEdits.create_edit(d3, VanillaEdits.resolve(pick_reply("object", LAMP_POS, LAMP_OID, LAMP_LOC), null, null), null)
	d3.undo("project")
	check(loader.save_project(d3, p3) == OK, "saved after undo")
	pj = JSON.parse_string(FileAccess.get_file_as_string(p3.path_join("project.json")))
	check(pj["layers"] == ["island"] and loader.load_project(p3) != null, "undone add: project.json unchanged and loadable")
	# a second added layer named like an existing folder gets its own
	var d4 := loader.load_project(p)
	VanillaEdits.add_layer(d4)
	check(loader.save_project(d4, p) == OK and d4.meta["project"]["layers"] == ["island", "base_edits", "base_edits_2"],
		"a second Base edits layer gets base_edits_2 (%s)" % str(d4.meta["project"]["layers"]))
