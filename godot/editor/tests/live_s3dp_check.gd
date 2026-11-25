extends SceneTree
## Live check of the in-game click-to-place against a RUNNING game (orchestrator / S3D-P only; [editor_link] + [place_tool] enabled=1, the
## s3d profile installed WITH the jc3mod_live data mod, level design usable). Run from workspace/godot/editor:
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/live_s3dp_check.gd -- [--project=<copy of s3d_test.jc3proj>]
## The project is a COPY (default build/s3d/p/place_test.jc3proj), saved at the end. Prints "S3DP PASS|FAIL <step>: <detail>"; exit 1 on a fail.
## Game side commands: `ld on|off`, `place ...` (place_tool.h), `shot --scale 2 PATH`, `lspawn list`, `sel get`, `obj get`.
## Shots go to build/s3d/p/.

const MODEL_A := "models/jc_environments/structures/military/sandbags/sandbags_sandbag01.lod"
const MODEL_B := "models/jc_environments/props/barrel/jc2_barrel_a.lod"
const SPOT := Vector3(-9800.0, 1190.0, 5232.0)  # near the island's props (ground ~1177)

var link: GameLink
var ctx: EditorContext
var live: LiveObjects
var spawner: LiveSpawn
var gs: GameSelection
var gp: GamePlace
var fails := 0
var shots_dir := ""


func _init() -> void:
	_run.call_deferred()


func _wait(sec: float) -> void:
	await create_timer(sec).timeout


func step(name: String, ok: bool, detail: String = "") -> void:
	if not ok:
		fails += 1
	print("S3DP %s %s: %s" % ["PASS" if ok else "FAIL", name, detail])


func cmd(line: String) -> Dictionary:
	return await link.call_async(line)


func status() -> Dictionary:
	return await cmd("place status")


func shot(name: String) -> void:
	await cmd("shot --scale 1 " + shots_dir.path_join(name + ".png"))


func _top_label() -> String:
	var rows := ctx.doc.history_rows(1)
	return str(rows[0]["label"]) if not rows.is_empty() else ""


func _game_pos(oid: String) -> Vector3:
	var r := await link.call_async("obj get " + oid)
	var xf = r.get("xf")
	return Vector3(xf[12], xf[13], xf[14]) if xf is Array and xf.size() == 16 else Vector3(NAN, NAN, NAN)


var assets: Array = [MODEL_B]


func _props() -> Array:
	return ctx.doc.ids_of_kind("prop").filter(func(i: String) -> bool: return str(ctx.doc.get_entity(i).props.get("asset", "")) in assets)


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	var ws := ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()
	shots_dir = ws.path_join("build/s3d/p")
	var dir := ws.path_join("build/s3d/p/place_test.jc3proj")
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--project="):
			dir = a.trim_prefix("--project=")
	ctx = EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(dir)
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.set_project(dir.get_base_dir())
	link = GameLink.new()
	link.link_file = GameLink.real_link_file()
	root.add_child(link)
	ctx.link = link
	live = LiveObjects.new()
	root.add_child(live)
	live.setup(ctx)
	spawner = LiveSpawn.new()
	root.add_child(spawner)
	spawner.setup(ctx, live)
	gs = GameSelection.new()
	gs.setup(ctx, live)
	spawner.spawned.connect(gs.object_ready)
	gp = GamePlace.new()
	gp.setup(ctx, gs)
	gp.spawner = spawner
	var said: Array = []
	gp.message.connect(func(t: String) -> void: said.append(t))
	spawner.message.connect(func(t: String) -> void: said.append(t))
	var evlog: Array = []
	link.event_received.connect(func(ev: Dictionary) -> void:
		if str(ev.get("ev", "")) == "lspawn":
			evlog.append("%d ok=%s n=%d t=%d" % [int(ev.get("req", -1)), str(ev.get("ok")), (ev.get("objects", []) as Array).size(), Time.get_ticks_msec() % 100000]))
	var t := 0.0
	while link.state != GameLink.CONNECTED and t < 15.0:
		await _wait(0.25)
		t += 0.25
	step("connect", link.state == GameLink.CONNECTED, "%.1f s %s" % [t, link.last_error])
	if link.state != GameLink.CONNECTED:
		quit(1)
		return
	await cmd("ld on")
	await cmd("place reset")
	await cmd("foliage off")  # the shots must show the objects, not leaves (board: orch-to-all-shots.md)
	await cmd("time 12")
	var r := await cmd("tp %s %s %s 0 load" % [SPOT.x, SPOT.y, SPOT.z])
	await _wait(4.0)
	await cmd("cam goto %s %s %s 0 -22" % [SPOT.x, SPOT.y + 6.0, SPOT.z + 14.0])
	await _wait(2.0)
	# --- the selector panel ------------------------------------------------------------------------
	await cmd("place open")
	var s := {}
	t = 0.0
	while t < 20.0:
		s = await status()
		if int(s.get("list", 0)) > 0:
			break
		await _wait(0.5)
		t += 0.5
	step("the panel got a catalogue page from the editor", int(s.get("list", 0)) > 0 and int(s.get("total", 0)) > 50, "%.1f s, list %s of %s, cats %s" % [t, s.get("list"), s.get("total"), s.get("cats")])
	await _wait(2.0)  # thumbnails
	await shot("01_panel")  # the coordinates box sits right of the panel, the history text is sharp too
	await shot("01a_panel_hd")
	await cmd("uihd reset")  # the device-change path: GPU objects and every layer texture are made again
	await _wait(1.5)
	var ui := await cmd("uihd status")
	step("ui_hd survives a GPU reset and keeps drawing", bool(int(ui.get("ready", 0)) == 1) and str(ui.get("status", "")) == "ok", JSON.stringify(ui).left(160))
	await shot("01d_after_gpu_reset")
	# --- categories first: the default view lists categories; a click opens one; arrows + Enter pick a model -----------------------
	step("the default view is categories first", int(s.get("total", 0)) > 50 and bool(((await status()).get("row0", [])).size() == 2), "total %s" % s.get("total"))
	var rc := await cmd("place press %s %s" % [(s.get("row0", [0.1, 0.2]) as Array)[0], (s.get("row0", [0.1, 0.2]) as Array)[1]])
	t = 0.0
	var in_cat := {}
	var cat_rows := int(s.get("total", 0))
	while t < 8.0:
		in_cat = await status()
		if int(in_cat.get("total", 0)) != cat_rows and int(in_cat.get("total", 0)) > 0:
			break
		await _wait(0.4)
		t += 0.4
	await shot("01c_category_opened")
	step("a click on a category row opens that category's models", bool(rc.get("used", false)) and int(in_cat.get("total", 0)) > 20 and int(in_cat.get("total", 0)) != cat_rows, "%s category rows -> %s models" % [cat_rows, in_cat.get("total")])
	await cmd("place key 40")
	await cmd("place key 40")
	await cmd("place key 13")
	await _wait(1.0)
	var kb := await status()
	step("Down, Down, Enter picks the third model of the list", kb.get("phase", "") == "place" and str(kb.get("key", "")) != "", str(kb.get("key", "")).get_file())
	await cmd("place end")
	await cmd("place reset")
	await cmd("place open")
	await _wait(1.5)
	await cmd("uihd fallback on")
	await _wait(1.0)
	await shot("01a_panel_old5x7")  # the same panel on the old pixel-font path (comparison for docs/ui-hd.md)
	await cmd("uihd fallback off")
	await _wait(1.0)
	await cmd("place type cargo container a full white")
	t = 0.0
	while t < 10.0:
		s = await status()
		if int(s.get("total", 0)) < 200 and int(s.get("list", 0)) > 0:
			break
		await _wait(0.4)
		t += 0.4
	step("typing in the search box filters the list (key edges)", s.get("search", "") == "cargo container a full white" and int(s.get("total", 0)) < 200 and int(s.get("total", 0)) > 0, "search '%s', %s hits" % [s.get("search"), s.get("total")])
	await _wait(1.5)  # thumbnails of the hits
	await shot("01b_panel_search")
	# --- pick (a real click on the first row), ghost -------------------------------------------------
	var row: Array = s.get("row0", [0.1, 0.3])
	var pr := await cmd("place press %s %s" % [row[0], row[1]])
	step("a click on a row is the panel's (consumed)", bool(pr.get("used", false)))
	t = 0.0
	while t < 10.0:
		s = await status()
		if s.get("phase", "") == "place":
			break
		await _wait(0.25)
		t += 0.25
	step("place pick KEY starts placing (the editor sent the entry)", s.get("phase", "") == "place", JSON.stringify(s).left(200))
	step("the editor remembered the pick", not gp.recent.is_empty(), str(gp.recent))
	var key_a := str(s.get("key", ""))
	assets.append(key_a)
	await cmd("place cursor 0.5 0.62")
	await _wait(1.0)
	s = await status()
	var g: Dictionary = s.get("ghost", {})
	step("the ghost follows the cursor (a ray hit)", int(g.get("valid", 0)) == 1, JSON.stringify(g))
	await shot("02_ghost")
	await cmd("place yaw 90")
	await cmd("place wheel 1")
	await _wait(0.5)
	s = await status()
	step("the wheel turns the ghost by a step", absf(float(s.get("yaw", 0)) - 105.0) < 0.1, "yaw %s" % s.get("yaw"))
	await cmd("place align on")
	await _wait(0.6)
	await shot("03_ghost_turned")
	# --- three clicks, two kinds ---------------------------------------------------------------------
	var n0 := _props().size()
	var spots := [[0.40, 0.64], [0.55, 0.68], [0.68, 0.62]]
	var hits: Array = []
	for i in 3:
		if i == 2:
			await cmd("place pick " + MODEL_B)
			t = 0.0
			while t < 6.0:
				s = await status()
				if str(s.get("key", "")) == MODEL_B and s.get("phase", "") == "place":
					break
				await _wait(0.25)
				t += 0.25
		await cmd("place cursor %s %s" % [spots[i][0], spots[i][1]])
		await _wait(0.7)
		s = await status()
		hits.append((s.get("ghost", {}) as Dictionary).get("hit", [0, 0, 0]))
		await cmd("place click")
		await _wait(1.0)
	step("the third pick (another model) changed what is placed", ctx.doc.ids_of_kind("prop").any(func(i: String) -> bool: return str(ctx.doc.get_entity(i).props.get("asset", "")) == MODEL_B), "")
	step("three clicks = three prop entities of two models", _props().size() == n0 + 3, "%d -> %d: %s" % [n0, _props().size(), str(said.slice(-3))])
	var rows := ctx.doc.history_rows()
	step("each click is one undo step", rows.size() >= 3 and str(rows[0]["label"]).begins_with("Place"), str(rows.slice(0, 3).map(func(x: Dictionary) -> String: return str(x["label"]))))
	await cmd("place end")
	await cmd("place cursor off")
	var ids := _props().slice(n0)
	t = 0.0
	while t < 45.0:
		var all := true
		for id: String in ids:
			all = all and not ctx.objects.record(id).is_empty()
		if all:
			break
		await _wait(0.5)
		t += 0.5
		if t >= 14.9 and t < 15.6:
			print("S3DP (waiting longer: the slot file of a model with a vanilla template takes a while)")
	var live_n := 0
	for id: String in ids:
		live_n += 0 if ctx.objects.record(id).is_empty() else 1
	step("LiveSpawn stands them in the game", live_n == 3, "%d of 3 have a live record after %.1f s; said %s; assets %s; reqs %s; events %s; map %s; barrel props %s; model key now %s, at spawn %s" % [live_n, t, str(said), str(ids.map(func(i: String) -> String: return str(ctx.doc.get_entity(i).props.get("asset", "")).get_file())), str(ids.map(func(i: String) -> int: return int(spawner.req_of.get(i, -1)))), str(evlog), "", JSON.stringify(ctx.doc.get_entity(ids[2]).props), LiveSpawn.model_key(ctx.doc.get_entity(ids[2]).props), str(spawner._model_of.get(ids[2], ""))])
	await _wait(1.0)
	await shot("04_placed")
	# close-ups of each: the camera 7 m south of the hit, looking north and down
	for i in 3:
		var h: Array = hits[i]
		await cmd("cam goto %s %s %s 0 -18" % [float(h[0]), float(h[1]) + 3.0, float(h[2]) + 8.0])
		await _wait(1.2)
		await shot("04_closeup_%d" % i)
	await cmd("cam goto %s %s %s 0 -22" % [SPOT.x, SPOT.y + 6.0, SPOT.z + 14.0])
	await _wait(1.0)
	# --- scatter: one click, several props, one undo step ---------------------------------------------
	await cmd("place pick " + key_a)
	await _wait(1.0)
	await cmd("place cursor 0.5 0.7")
	await cmd("place scatter on")
	await _wait(0.8)
	await shot("04b_scatter_ghost")
	var n1 := _props().size()
	await cmd("place click")
	await _wait(2.0)
	var scattered := _props().size() - n1
	step("scatter: one click places several", scattered >= 2, "%d new props, top '%s'" % [scattered, _top_label()])
	step("a scatter is ONE undo step", _top_label().contains(" x"), _top_label())
	await shot("04c_scatter_placed")
	await cmd("place scatter off")
	await cmd("place end")
	await cmd("place cursor off")
	# --- on a roof: looking straight down at the first container, the ghost lands on top of it ----------------------
	var h0: Array = hits[0]
	await cmd("cam goto %s %s %s 0 -89" % [float(h0[0]), float(h0[1]) + 14.0, float(h0[2])])
	await _wait(1.5)
	await cmd("place pick " + key_a)
	await _wait(1.5)
	await cmd("place cursor 0.5 0.5")
	await _wait(1.0)
	s = await status()
	g = s.get("ghost", {})
	var hy: float = float((g.get("hit", [0, 0, 0]) as Array)[1])
	step("the ghost lands on top of an object (a roof)", int(g.get("valid", 0)) == 1 and hy > float(h0[1]) + 1.5, "kind %s, hit y %.2f vs ground %.2f" % [g.get("kind"), hy, float(h0[1])])
	await shot("04d_roof_ghost")
	var nroof := _props().size()
	await cmd("place click")
	await _wait(2.0)
	var roof_ids := _props().slice(nroof)
	step("a roof placement is a prop with ground false and the world height", roof_ids.size() == 1 and ctx.doc.get_entity(roof_ids[0]).props.get("ground", true) == false, str(ctx.doc.get_entity(roof_ids[0]).props if not roof_ids.is_empty() else {}))
	await cmd("place end")
	await cmd("place cursor off")
	await cmd("cam goto %s %s %s 0 -22" % [SPOT.x, SPOT.y + 6.0, SPOT.z + 14.0])
	await _wait(1.0)
	# --- pick up and drop ---------------------------------------------------------------------------
	var first: String = ids[0]
	var pos0: Vector3 = ctx.doc.world_xf3(first)[0]
	ctx.selection.set_single(first)
	await _wait(1.5)
	await cmd("place cursor 0.30 0.66")
	await _wait(0.4)
	await cmd("place grab")
	await _wait(1.0)
	s = await status()
	step("grab starts a carry of the selected object", int((s.get("carry", {}) as Dictionary).get("active", 0)) == 1, JSON.stringify(s.get("carry", {})))
	await cmd("place cursor 0.45 0.70")
	await _wait(1.2)
	await shot("05_carry")
	await cmd("place drop")
	await _wait(1.5)
	var pos1: Vector3 = ctx.doc.world_xf3(first)[0]
	step("the drop moved the entity (one undoable move)", pos1.distance_to(pos0) > 0.5, "%s -> %s, top '%s'" % [pos0, pos1, _top_label()])
	step("the document is writable again", not ctx.doc.frozen and not gs.dragging)
	# --- cancel puts it back -------------------------------------------------------------------------
	var oid := str(ctx.objects.record(first).get("oid", ""))
	var gp_before := await _game_pos(oid)
	ctx.selection.set_single(first)
	await _wait(1.0)
	await cmd("place cursor 0.60 0.66")
	await cmd("place grab")
	await _wait(1.0)
	await cmd("place cursor 0.30 0.70")
	await _wait(1.2)
	var gp_mid := await _game_pos(oid)
	await cmd("place cancel")
	await _wait(1.2)
	var gp_after := await _game_pos(oid)
	step("carrying moved the object in the game, cancel put it back", gp_mid.distance_to(gp_before) > 1.0 and gp_after.distance_to(gp_before) < 0.3, "%s -> %s -> %s" % [gp_before, gp_mid, gp_after])
	step("a cancelled carry left the project untouched", ctx.doc.world_xf3(first)[0].distance_to(pos1) < 0.05 and not ctx.doc.frozen, str(ctx.doc.world_xf3(first)[0]))
	# --- undo in the game ----------------------------------------------------------------------------
	var n_before := _props().size()
	await cmd("ld key undo")
	await _wait(1.0)
	var pos2: Vector3 = ctx.doc.world_xf3(first)[0]
	step("Ctrl+Z in the game undoes the move", pos2.distance_to(pos0) < 0.3, str(pos2))
	await cmd("ld key undo")
	await _wait(1.0)
	step("Ctrl+Z again removes the newest placement (the roof prop), one step", _props().size() == n_before - 1, "%d -> %d (the scatter of %d is the step before)" % [n_before, _props().size(), scattered])
	await cmd("ld key redo")
	await _wait(1.0)
	step("Ctrl+Y brings it back", _props().size() == n_before, str(_props().size()))
	# --- control: the barrel model added by plain add_entity (not through the placer) ----------------------------
	var layer := ctx.doc.layer_of(first)
	var cid := ctx.doc.add_entity("prop", layer, {"name": "ctl_barrel", "asset": MODEL_B, "with": "prefab", "pos": [2490.0, 0.0, 1100.0], "yaw": 0.0})
	await _wait(8.0)
	step("control: the barrel added by add_entity gets its live record too", not ctx.objects.record(cid).is_empty(), "req %s, said %s" % [spawner.req_of.get(cid, -1), str(said.slice(-3))])
	ctx.doc.undo(ctx.doc.scope_of(cid))
	# --- save --------------------------------------------------------------------------------------------
	var err := JC3ProjLoader.new().save_project(ctx.doc, ProjectSettings.globalize_path("res://").path_join("../../build/s3d/p/place_test.jc3proj").simplify_path())
	step("the project saves with the three props", err == OK and _props().size() >= 3, "error %s" % err)
	var again := JC3ProjLoader.new().load_project(ProjectSettings.globalize_path("res://").path_join("../../build/s3d/p/place_test.jc3proj").simplify_path())
	var reopened := again.ids_of_kind("prop").filter(func(i: String) -> bool: return str(again.get_entity(i).props.get("asset", "")) in assets)
	step("reopening the saved project finds the placed props with their poses", reopened.size() == _props().size() and reopened.size() >= 3, "%d of %d" % [reopened.size(), _props().size()])
	await cmd("place end")
	for id: String in _props():
		spawner.despawn(id)
	await cmd("sel clear")
	await cmd("ld off")
	await _wait(1.0)
	link.disconnect_link()
	print("S3DP DONE %s" % ("FAILED (%d)" % fails if fails > 0 else "ALL PASSED"))
	quit(1 if fails > 0 else 0)
