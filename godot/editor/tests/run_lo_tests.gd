extends SceneTree
## LO tests: LiveSpawn (core/live_spawn.gd, location-native live adds, docs/research/LO_live_objects.md LO-5) against a stub link that answers
## `lo add <loc> <bundle> <16 floats> inst keep tag=<id>` / `lo rm` / `lo list` / `lo clear` like the live_locations DLL feature (one bundle per
## model, every add its own user-data word, a registry by tag); the bundle is written by the real tools/editor/live_ee.py --ids instance (into
## build/lo_test/dropzone).
## Checks: an added prop goes out as ONE `lo add` at the pose LiveObjects uses into its layer's props location, gets a live record with full keys
## (record / entity_of), moves live (obj move of its key), a second placement of the same model reuses the bundle (no new file, same path) with
## other keys, a model change re-adds it from another bundle and removes the old copy, Delete removes it (`lo rm tag=`), after_sync drops the copies
## the build has and re-adds one the reload took away, a paste is added once at its final place, the first connection clears what an earlier
## editor session left (`lo clear`), a light is added (and re-added when moved), a location_grid prop goes into its cell's location.
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64.exe --headless --path . -s res://tests/run_lo_tests.gd

const TOKEN := "lo-token"
const ASSET := "models/jc_environments/structures/industrial/cargo_container_a/cargo_container_a_full_white.lod"
const ASSET2 := "models/jc_environments/structures/modern/cafe_furniture_c/cafe_furniture_c_chair_a.lod"

var fails := 0
var checks := 0
var stub: Stub


class Stub:
	extends RefCounted
	var server := TCPServer.new()
	var port := 0
	var peers: Array = []
	var next_ud := 7
	var adds: Array = []  # {"loc", "path", "xf", "tag", "ud"}
	var registry: Dictionary = {}  # tag -> ud
	var removed_tags: Array = []
	var lines: Array = []  # every command line it got
	var removed_keys: Array = []
	var clears := 0
	var moves: Dictionary = {}  # key -> last 16 floats
	var game: Dictionary = {}  # key -> xf (what obj get answers)
	var oids_of: Callable  # bundle path -> [oid48, ...] (live_ee.py's objects)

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
			_send(p["peer"], {"ok": true, "proto": 1, "pid": 4343})
			return
		var id := int(line.substr(1, line.find(" ") - 1))
		var w := line.substr(line.find(" ") + 1).split(" ")
		lines.append(line.substr(line.find(" ") + 1))
		var reply := {"ok": true, "id": id}
		if w[0] == "lo" and w[1] == "add":
			var xf: Array = []
			for i in 16:
				xf.append(float(w[4 + i]))
			var tag := ""
			for k in range(20, w.size()):
				if w[k].begins_with("tag="):
					tag = w[k].substr(4)
			var ud := next_ud
			next_ud += 1
			adds.append({"loc": w[2], "path": w[3], "xf": xf, "tag": tag, "ud": ud, "opts": w.slice(20)})
			registry[tag] = ud
			var objs: Array = []
			for o: String in oids_of.call(w[3]):
				var k := LiveSpawn.key_of(o, ud)
				game[k] = xf
				objs.append({"oid": o, "oid_raw": k, "ud": ud, "cls": "CRigidObject"})
			reply.merge({"req": 1, "ud": ud, "added": objs.size(), "loc": w[2], "objects": objs})
		elif w[0] == "lo" and w[1] == "rm":
			if w[2].begins_with("tag="):
				removed_tags.append(w[2].substr(4))
				registry.erase(w[2].substr(4))
			else:
				removed_keys.append(w[2])
		elif w[0] == "lo" and w[1] == "clear":
			clears += 1
			reply["dropped"] = registry.size()
			registry.clear()
		elif w[0] == "lo" and w[1] == "list":
			reply["registry"] = registry.keys().map(func(t: String) -> Dictionary: return {"tag": t, "ud": registry[t], "state": "live"})
		elif w[0] == "obj" and w[1] == "get":
			reply.merge({"found": game.has(w[2]), "oid": w[2], "xf": game.get(w[2]), "motion": 1, "cls": "CRigidObject"})
		elif w[0] == "obj" and w[1] == "move":
			var k := 2
			while k + 16 < w.size():
				var xf: Array = []
				for i in 16:
					xf.append(float(w[k + 1 + i]))
				moves[w[k]] = xf
				game[w[k]] = xf
				k += 17
			reply.merge({"oid": w[2], "route": "rigid_static"})
		_send(p["peer"], reply)

	func _send(peer: StreamPeerTCP, d: Dictionary) -> void:
		peer.put_data((JSON.stringify(d) + "\n").to_utf8_buffer())


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/lo_test")
	DirAccess.make_dir_recursive_absolute(d.path_join("out"))
	return d


func until(cond: Callable, link: GameLink, ms: int = 15000) -> bool:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		stub.pump()
		link.poll()
		if cond.call():
			return true
		await process_frame
	return false


func near(a: Array, b: Array, eps: float = 0.01) -> bool:
	if a.size() != b.size():
		return false
	for i in a.size():
		if absf(float(a[i]) - float(b[i])) > eps:
			return false
	return true


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	await test_lo()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_lo() -> void:
	print("LO: LiveSpawn (location-native adds) against the stub")
	stub = Stub.new()
	check(stub.start(), "stub listening")
	var lf := _tmp().path_join("jc3mod_link.json")
	var f := FileAccess.open(lf, FileAccess.WRITE)
	f.store_string(JSON.stringify({"proto": 1, "port": stub.port, "token": TOKEN, "pid": 4343}))
	f.close()
	var ctx := EditorContext.new()
	ctx.doc = StubProjectLoader.new().make_test_project()
	ctx.doc.execute(Commands.RemoveEntity.new("ent_lamp"))  # the stub project's unbuilt lamp would be added live on connect
	ctx.doc.dirty = false
	ctx.link = GameLink.new()
	ctx.link.link_file = lf
	ctx.link.retry_ms = 50
	root.add_child(ctx.link)
	ctx.project = {"build": _tmp(), "dir": BuildRunner.workspace().path_join("projects/hm_island.jc3proj")}  # (read only) titles come from the builder's rule (live_ee.py --where) on a real project
	var live := LiveObjects.new()
	root.add_child(live)
	live.setup(ctx)
	live.ground_y = func(_w: Vector2) -> float: return 50.0
	var ls := LiveSpawn.new()
	root.add_child(ls)
	ls.dropzone = _tmp().path_join("dropzone")
	ls.setup(ctx, live)
	var said: Array = []
	ls.message.connect(func(t: String) -> void: said.append(t))
	stub.oids_of = func(path: String) -> Array:
		for m: Dictionary in ls._models.values():
			if str(m["path"]) == path:
				return ((m["res"] as Dictionary).get("objects", []) as Array).map(func(o: Dictionary) -> String: return str(o["oid"]))
		return []
	check(await until(func() -> bool: return ctx.link.is_connected_to_game() and stub.clears == 1, ctx.link),
		"connected; the first connection clears an earlier editor session's copies (lo clear)")
	var d := ctx.doc
	var id := d.add_entity("prop", "ent_island", {"name": "box", "asset": ASSET, "with": "prefab", "pos": [10.0, 0.0, 20.0], "yaw": 90.0})
	check(await until(func() -> bool: return not ctx.objects.record(id).is_empty(), ctx.link), "the added prop got a live record (%s)" % str(said))
	check(stub.adds.size() == 1, "ONE lo add for it")
	var a0: Dictionary = stub.adds[0] if not stub.adds.is_empty() else {}
	check(str(a0.get("loc", "")) == "locations/world_locations/jc3mod_island/island_props", "into the location the builder names (%s)" % a0.get("loc"))
	check(str(a0.get("tag", "")) == id and (a0.get("opts", []) as Array).has("inst") and (a0.get("opts", []) as Array).has("keep"),
		"inst keep tag=<entity id> (%s)" % str(a0.get("opts")))
	var want := LiveObjects.transform_to_xf(live.pose_now(id, null))
	check(near(a0.get("xf", []), want), "at the pose LiveObjects uses (ground 50 + y): %s" % str(a0.get("xf")))
	var path := str(a0.get("path", ""))
	check(path.begins_with("editor/live/") and path.ends_with(".ee") and FileAccess.file_exists(ls.dropzone.path_join(path)),
		"bundle written by live_ee.py --ids instance (%s)" % path)
	var rec := ctx.objects.record(id)
	var oid := str(rec.get("oid", ""))
	check(oid.length() == 16 and int(rec.get("live", -1)) == int(a0.get("ud", -2)) and ctx.objects.entity_of(oid) == id and (rec.get("parts", []) as Array).size() >= 1,
		"its record holds the copy's full key %s (user-data word %s); entity_of finds it; prefab parts kept" % [oid, rec.get("live")])
	check(live.targets_of(id).size() >= 1 and str(live.targets_of(id)[0][0]) == oid, "LiveObjects targets it by key: %s" % str(live.targets_of(id)))
	# moves live afterwards
	d.execute(Commands.SetProperty.new(id, "pos", [14.0, 0.0, 20.0]))
	check(await until(func() -> bool: return stub.moves.has(oid) and absf(float(stub.moves[oid][12]) - (float(want[12]) + 4.0)) < 0.01, ctx.link),
		"a move after the add goes out as obj move of its key (+4 m in x)")
	# the same model again: the same bundle, its own keys
	var id_b := d.add_entity("prop", "ent_island", {"name": "box_b", "asset": ASSET, "with": "prefab", "pos": [40.0, 0.0, 20.0], "yaw": 0.0})
	check(await until(func() -> bool: return not ctx.objects.record(id_b).is_empty(), ctx.link), "second placement of the model added")
	var oid_b := str(ctx.objects.record(id_b)["oid"])
	check(stub.adds.size() == 2 and str(stub.adds[1]["path"]) == path and ls._models.size() == 1, "it reused the bundle (one file for one model)")
	check(oid_b != oid and ObjectsMap.oid48_of_key(oid_b) == ObjectsMap.oid48_of_key(oid) and ctx.objects.entity_of(oid_b) == id_b,
		"same objectid48, another full key, each finds its own entity (%s / %s)" % [oid, oid_b])
	# a model change: another bundle, the old copy removed
	d.execute(Commands.SetProperty.new(id, "asset", ASSET2))
	check(await until(func() -> bool: return stub.adds.size() == 3 and not ctx.objects.record(id).is_empty() and str(ctx.objects.record(id)["oid"]) != oid, ctx.link),
		"asset change: added again from another bundle")
	check(str(stub.adds[2]["path"]) != path and stub.removed_tags.has(id), "new bundle; the old copy removed (lo rm tag=)")
	# delete
	var n_rm := stub.removed_tags.size()
	d.execute(Commands.RemoveEntity.new(id))
	check(await until(func() -> bool: return stub.removed_tags.size() == n_rm + 1, ctx.link), "delete removes its copy")
	check(ctx.objects.record(id).is_empty() and not ctx.objects.live.has(id), "no live record left for it")
	# after_sync: a built entity loses its copy; an unbuilt one the reload took away (no registry entry) is added again
	var id_c := d.add_entity("prop", "ent_island", {"name": "box_c", "asset": ASSET, "with": "prefab", "pos": [55.0, 0.0, 20.0], "yaw": 0.0})
	check(await until(func() -> bool: return not ctx.objects.record(id_c).is_empty(), ctx.link), "box_c added")
	ctx.objects.entities[id_b] = {"kind": "prop", "oid": "0000000000aa", "class": "CRigidObject"}  # as if the build placed it
	stub.registry.erase(id_c)  # as if `reload locations` made the DLL forget it (added while the build ran: not in the files)
	var n_adds := stub.adds.size()
	ls.after_sync()
	check(await until(func() -> bool: return stub.removed_tags.has(id_b), ctx.link), "after_sync removes the copy of a built entity")
	check(not ctx.objects.live.has(id_b), "its live record is gone (the built one answers)")
	check(await until(func() -> bool: return stub.adds.size() == n_adds + 1 and str(stub.adds[-1]["tag"]) == id_c, ctx.link),
		"the copy the reload took away (not built) is added again")
	# paste / duplicate: the copy is added at its own place (Clipboard.paste adds it on the original, then moves it in the same call)
	var id_d := d.add_entity("prop", "ent_island", {"name": "box_d", "asset": ASSET, "with": "prefab", "pos": [70.0, 0.0, 20.0], "yaw": 0.0})
	check(await until(func() -> bool: return not ctx.objects.record(id_d).is_empty(), ctx.link), "box_d added")
	var n_before := stub.adds.size()
	Clipboard.copy(d, [id_d])
	var pasted: Array = Clipboard.paste(d, d.world_pos(id_d) + Vector2(30.0, 0.0))
	check(pasted.size() == 1, "pasted one copy")
	var cp: String = pasted[0] if pasted.size() == 1 else ""
	check(await until(func() -> bool: return not ctx.objects.record(cp).is_empty(), ctx.link), "the copy added")
	var at: Array = stub.adds[-1]["xf"] if stub.adds.size() > n_before else []
	var cpose := live.pose_now(cp, null).origin
	check(at.size() == 16 and absf(float(at[12]) - cpose.x) < 0.01 and absf(float(at[14]) - cpose.z) < 0.01,
		"the copy's ONE add is at its final place x %.2f (not on the original's x %.2f): %s" % [cpose.x, live.pose_now(id_d, null).origin.x, str(at.slice(12, 15))])
	check(stub.adds.size() == n_before + 1, "one add for the copy, nothing extra")
	Clipboard.snaps = []
	# a light: its own bundle (kind light), added live; a move makes the copy again at the new pose (LiveObjects does not move lights)
	var n_l := stub.adds.size()
	var id_l := d.add_entity("light", "ent_island", {"name": "lamp_live", "pos": [100.0, 3.0, 20.0], "yaw": 0.0, "radius": 6.0, "spot": true, "pitch": -30.0})
	check(await until(func() -> bool: return not ctx.objects.record(id_l).is_empty(), ctx.link), "a light entity is added live (%s)" % str(said.slice(-1)))
	check(stub.adds.size() == n_l + 1 and str(ls._models[ls.model_key_of(id_l)]["res"]["objects"][0]["class"]) == "CDynamicLightObject", "its bundle holds a CDynamicLightObject")
	check(LiveSpawn.model_key(ls.spec_props(id_l)).contains("pitch"), "a light's beam pitch is part of its model, not its pose")
	var n_rm2 := stub.removed_tags.size()
	d.execute(Commands.SetProperty.new(id_l, "pos", [104.0, 3.0, 20.0]))
	check(await until(func() -> bool: return stub.adds.size() == n_l + 2 and stub.removed_tags.size() == n_rm2 + 1, ctx.link),
		"moving the light removes its copy and adds it again")
	check(stub.adds.size() == n_l + 2 and absf(float(stub.adds[-1]["xf"][12]) - live.pose_now(id_l, null).origin.x) < 0.01, "at the new pose")
	# location_grid: its cell's location from the builder's own rule (live_ee.py --where on the project)
	var n_g := stub.adds.size()
	var id_g := d.add_entity("prop", "ent_island", {"name": "box_g", "asset": ASSET, "pos": [90.0, 0.0, 20.0], "yaw": 0.0, "location": "grid_props", "location_grid": 256.0})
	check(await until(func() -> bool: return stub.adds.size() == n_g + 1, ctx.link, 30000), "a location_grid prop is added live once its cell is known (%s)" % str(said.slice(-2)))
	var gl := str(stub.adds[-1]["loc"]) if stub.adds.size() > n_g else ""
	check(gl.contains("/grid_props_") and gl.get_file().split("_")[-1].contains("x"), "into its cell's location (%s)" % gl)
	check(await until(func() -> bool: return stub.lines.any(func(l: String) -> bool: return l.begins_with("world locbox locations/") and l.contains("_props ")), ctx.link),
		"the live copies' location gets the row the next build writes (world locbox): %s" % str(stub.lines.filter(func(l: String) -> bool: return l.begins_with("world locbox")).slice(0, 2)))
	# blink fix: a settle whose props location changed only by live copies keeps it loaded (plan --live) and the copies take the build's keys
	var id_x := d.add_entity("prop", "ent_island", {"name": "box_x", "asset": ASSET, "pos": [120.0, 0.0, 20.0], "yaw": 0.0})
	check(await until(func() -> bool: return not ctx.objects.record(id_x).is_empty() and ctx.objects.live.has(id_x), ctx.link), "box_x added")
	var live_rec: Dictionary = ctx.objects.live[id_x]
	var built_rec: Dictionary = live_rec.duplicate(true)
	built_rec["oid"] = "aa00000000%02x" % 1
	built_rec["nested"] = (live_rec.get("nested", []) as Array).map(func(_n) -> String: return "bb000000%04x" % randi_range(0, 65535))
	built_rec["parts"] = (live_rec.get("parts", []) as Array).map(func(pp: Dictionary) -> Dictionary:
		var q := pp.duplicate(true)
		q["oid"] = "cc000000%04x" % randi_range(0, 65535)
		q["nested"] = (pp.get("nested", []) as Array).map(func(_n) -> String: return "dd000000%04x" % randi_range(0, 65535))
		return q)
	built_rec.merge({"step": "props", "location": "locations/world_locations/jc3mod_island/island_props"}, true)
	var old_built := {"ent_old": {"oid": "0123456789ab", "pos": [1.0, 2.0, 3.0], "step": "props", "location": "locations/world_locations/jc3mod_island/island_props"}}
	ctx.objects.entities = old_built.duplicate(true)
	ls.begin_build()
	var bd := _tmp().path_join("bf_build")
	DirAccess.make_dir_recursive_absolute(bd.path_join("out"))
	var ents := old_built.duplicate(true)
	ents[id_x] = built_rec
	var fo := FileAccess.open(bd.path_join("out/objects.json"), FileAccess.WRITE)
	fo.store_string(JSON.stringify({"format": "jc3-objects", "entities": ents}))
	fo.close()
	var sha := "0123456789abcdef0123456789abcdef01234567"
	var fm := FileAccess.open(bd.path_join("manifest.json"), FileAccess.WRITE)
	fm.store_string(JSON.stringify({"files": {"locations/world_locations/jc3mod_island/island_props.nl": {"sha1": sha, "step": "props"}}}))
	fm.close()
	var args := ls.plan_args(bd)
	check(args == ["--live", "locations/world_locations/jc3mod_island/island_props.nl=" + sha], "plan --live for the location that changed only by a live copy: %s" % str(args))
	ents["ent_old"]["pos"] = [5.0, 2.0, 3.0]  # a built object moved as well: that location reloads
	fo = FileAccess.open(bd.path_join("out/objects.json"), FileAccess.WRITE)
	fo.store_string(JSON.stringify({"format": "jc3-objects", "entities": ents}))
	fo.close()
	check(ls.plan_args(bd).is_empty(), "a built object moved too: no --live (the reload stays)")
	ents["ent_old"]["pos"] = [1.0, 2.0, 3.0]
	fo = FileAccess.open(bd.path_join("out/objects.json"), FileAccess.WRITE)
	fo.store_string(JSON.stringify({"format": "jc3-objects", "entities": ents}))
	fo.close()
	ls.plan_args(bd)
	ctx.objects.entities = ents  # the build's objects.json is loaded after the sync
	var n_lines := stub.lines.size()
	ls.after_sync()
	var want_rk := "lo rekey " + str(live_rec["oid"]) + " " + str(built_rec["oid"])
	check(await until(func() -> bool: return stub.lines.slice(n_lines).any(func(l: String) -> bool: return l.begins_with(want_rk)), ctx.link), "after_sync: lo rekey live key -> build key (%s)" % str(stub.lines.slice(n_lines)))
	check(await until(func() -> bool: return stub.lines.slice(n_lines).has("lo forget tag=" + id_x), ctx.link), "then lo forget tag=<id> (not lo rm)")
	check(not stub.removed_tags.has(id_x) and not ctx.objects.live.has(id_x), "the copy is not removed; its live record is gone (the built one answers)")
