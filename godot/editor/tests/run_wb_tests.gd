extends SceneTree
## WB tests: water boxes on the map (core/water_check.gd, core/ground_probe.gd, ui/map/layers/water_layer.gd,
## ui/map/tools/water_level_tool.gd, ui/inspector/sections/water_section.gd, water_box's yaw enum through Schemas.props_of).
## Run (from workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_wb_tests.gd
## Exit code 0 = all passed. Uses hm_island's project files (copied to build/wb_test/) and the frozen build build/verify_n for
## the ground (its baked heightmap); skips the ground checks without it. The map is driven through MapView._gui_input.

var fails := 0
var checks := 0
var ws := ""
var tmp := ""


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
	ws = ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()
	tmp = ws.path_join("build/wb_test")
	var s := scene(copy_project())
	await process_frame
	test_install(s)
	test_schema()
	test_fit()
	test_resize(s)
	if not FileAccess.file_exists(ws.path_join("build/verify_n/work/heightmap/heightmap.npy")):
		print("  skip: no build/verify_n (the ground checks need its heightmap)")
	else:
		test_geometry(s)
		test_checks(s)
		test_level_tool(s)
		test_section(s)
		test_draw_and_pick(s)
		await test_status_bar()
	print("\n%d checks, %d failed" % [checks, fails])
	quit(1 if fails > 0 else 0)


func copy_project() -> String:
	var src := ws.path_join("projects/hm_island.jc3proj")
	var dst := tmp.path_join("proj.jc3proj")
	for rel in ["project.json", "layers/island/layer.json", "layers/island/entities.json", "layers/island/heightmap.png"]:
		DirAccess.make_dir_recursive_absolute(dst.path_join(rel).get_base_dir())
		DirAccess.copy_absolute(src.path_join(rel), dst.path_join(rel))
	return dst


func scene(proj: String) -> Dictionary:
	var ctx := EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(proj)
	ctx.doc.frozen = false  # hm_island is frozen now (FROZEN): the copy is a scratch project
	ctx.shortcuts = Shortcuts.new()
	ctx.project = {"dir": proj, "build": ws.path_join("build/verify_n")}
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(ctx.doc, ctx)
	ctx.tools = map.tools
	ctx.selection = map.selection
	var panel := BrushPanel.new()
	panel.cfg_path = tmp.path_join("ui.cfg")
	panel.install(ctx)
	root.add_child(panel)
	var lid: String = ctx.doc.ids_of_kind("layer")[0]
	var o := Document.xz(ctx.doc.get_entity(lid).props["origin"])
	map.focus_rect(Rect2(o + Vector2(1300, 2500), Vector2(400, 400)))
	return {"ctx": ctx, "map": map, "panel": panel, "o": o, "lid": lid}


func add_box(s: Dictionary, local: Vector2, water_m: float, size := Vector2(100, 100), yaw := 0.0) -> String:
	var doc: Document = s["ctx"].doc
	var p := local  # the island layer is the parent: pos is layer-local, y world-relative to the layer (origin y 0)
	return doc.add_entity("water_box", s["lid"], {"name": "lake", "pos": [p.x, HeightField.SEA + water_m, p.y], "yaw": yaw,
		"size": [size.x, size.y], "depth": 200.0})


func test_install(s: Dictionary) -> void:
	print("install")
	var map: MapView = s["map"]
	var p: BrushPanel = s["panel"]
	check(p.water != null and map.layer("water") == p.water, "the water layer is on the map")
	check(map.tools.set_tool_by_id("water_level"), "the water-level tool is registered")
	map.tools.reset()
	check(InspectorSections.for_kind("water_box").has(WaterSection.build), "the water box Inspector section is registered")
	check(p.water.toggle_label() == "Water boxes", "View > Map layers: Water boxes")


func test_schema() -> void:
	print("yaw as an enum")
	var d := Schemas.prop_def("water_box", "yaw")
	check(d.get("type") == "enum" and (d.get("options", []) as Array).size() == 4, "water_box yaw: 4 options (%s)" % d.get("type"))
	var names := Schemas.props_of("water_box").map(func(x: Dictionary) -> String: return x["name"])
	check(names.count("yaw") == 1 and names.find("yaw") == Schemas.props_of("prop").map(func(x: Dictionary) -> String: return x["name"]).find("yaw"),
		"one yaw row, where the common one is")
	check(Schemas.prop_def("prop", "yaw").get("type") == "float", "other kinds keep the float yaw")


## A volcano island: a crater (bed 60 m, rim `rim` m wide at 160 m, a notch to 140 m in the east) on slopes down to the sea.
static func volcano(p: Vector2, rim: float) -> float:
	var r := Vector2(p.x, p.y * 1.4).length()
	var top := 160.0 - 20.0 * exp(-pow(p.angle() / 0.2, 2.0))
	if r < 100.0:
		return HeightField.SEA + 60.0 + (top - 60.0) * pow(r / 100.0, 3.0)
	return HeightField.SEA + top - maxf(r - 100.0 - rim, 0.0) * 1.5


func test_fit() -> void:
	print("fill a crater (WaterFit)")
	for rim: float in [2.0, 80.0]:
		var ground := func(p: Vector2) -> float: return volcano(p, rim)
		var many := func(pts: PackedVector2Array) -> PackedFloat64Array:
			var out := PackedFloat64Array()
			for p in pts:
				out.append(ground.call(p))
			return out
		var t0 := Time.get_ticks_msec()
		var res := WaterFit.plan(many, Vector2(20, 10))
		var ms := Time.get_ticks_msec() - t0
		check(res["ok"] and absf(float(res["spill"]) - HeightField.SEA - 140.0) < 2.5, "rim %d m: it holds up to the notch (%.1f m)" % [roundi(rim), float(res.get("spill", 0)) - HeightField.SEA])
		var high := WaterFit.plan(many, Vector2(20, 10), HeightField.SEA + 135.0)
		check(high["ok"] and float(high["left"]) < 0.03, "at 135 m: %d boxes, %.1f %% uncovered (%d ms)" % [high["rects"].size(), 100.0 * float(high["left"]), ms])
		check(high["rects"].size() == 1 if rim > 10.0 else high["rects"].size() in range(2, 16), "a wide rim takes one box, a thin one several")
		var doc := Document.new()
		doc.load_entity("layer", "lyr", "", {"name": "isl", "origin": [0, 0]})
		var id := doc.add_entity("water_box", "lyr", {"name": "lake", "pos": [20.0, HeightField.SEA, 10.0], "yaw": 0, "size": [100, 100], "depth": 20})
		res = WaterFit.fill(doc, id, many, Vector2(20, 10))
		WaterFit.set_level(doc, WaterFit.lake_of(doc, id), HeightField.SEA + 135.0)
		res = WaterFit.refit(doc, id, many)
		var all := doc.ids_of_kind("water_box")
		check(res["ok"] and all.size() == high["rects"].size() and WaterFit.lake_of(doc, id).size() == all.size(), "the project has that lake: %d joined boxes" % all.size())
		var hangs := 0
		var low := 0.0
		for b: String in all:
			low = maxf(low, float(WaterCheck.check(doc, b, ground)["low_share"]))
			var r := WaterCheck.rect(doc, b)
			for i in 40:
				for j in 40:
					var p := r.position + r.size * Vector2((i + 0.5) / 40.0, (j + 0.5) / 40.0)
					hangs += int(ground.call(p) < HeightField.SEA + 135.0 and Vector2(p.x, p.y * 1.4).length() > 100.0)
		check(low <= WaterCheck.RIM_LOW_SHARE and hangs == 0, "no box ends in mid-air (rim %.1f %%) and none hangs over the slope (%d)" % [100.0 * low, hangs])
		var rim_low := INF
		for b: String in all:
			rim_low = minf(rim_low, float(WaterCheck.check(doc, b, ground)["lowest"]))
		check(rim_low > HeightField.SEA + 125.0, "the lake's lowest rim is its shore, not the bed under a shared edge (%.1f m)" % (rim_low - HeightField.SEA))
		WaterFit.set_level(doc, WaterFit.lake_of(doc, id), HeightField.SEA + 90.0)
		res = WaterFit.refit(doc, id, many)
		check(res["ok"] and doc.ids_of_kind("water_box").size() == res["rects"].size() and WaterCheck.rect(doc, id).size.x < 160.0, "lower water: a smaller lake (%s)" % WaterCheck.rect(doc, id).size)
		WaterFit.set_level(doc, WaterFit.lake_of(doc, id), HeightField.SEA + 150.0)
		res = WaterFit.refit(doc, id, many)
		check(not res["ok"] and "holds up to" in WaterFit.describe(res), "over the rim: '%s'" % WaterFit.describe(res))
	var slope := func(pts: PackedVector2Array) -> PackedFloat64Array:
		var out := PackedFloat64Array()
		for p in pts:
			out.append(HeightField.SEA + 50.0 + p.x * 0.1)
		return out
	check(not WaterFit.plan(slope, Vector2.ZERO)["ok"], "a slope holds nothing")


func test_resize(s: Dictionary) -> void:
	print("resize by an edge or a corner")
	var map: MapView = s["map"]
	var doc: Document = map.doc
	map.tools.reset()
	for k: Array in [["water_box", 0.0], ["water_box", 90.0], ["pad", 30.0]]:
		var id := doc.add_entity(k[0], s["lid"], {"name": "bx", "pos": [1500.0, HeightField.SEA + 100.0, 2700.0], "yaw": k[1], "size": [100.0, 60.0], "depth": 20.0})
		map.selection.set_single(id)
		var p := BoxShape.pose(doc, id)
		var far := BoxShape.point(p, Vector2(-1, 0))
		var from := map.world_to_screen(BoxShape.point(p, Vector2(1, 0)))
		var to := from + map.world_to_screen(Document.rot(Vector2(25, 0), k[1])) - map.world_to_screen(Vector2.ZERO)
		check(map.boxes.cursor(from) >= 0 and map.boxes.cursor(map.world_to_screen(p["centre"])) < 0, "%s %d°: the pointer shows the edge" % [k[0], k[1]])
		drag(map, from, to)
		var q := BoxShape.pose(doc, id)
		check((q["size"] as Vector2).is_equal_approx(Vector2(125, 60)) and BoxShape.point(q, Vector2(-1, 0)).distance_to(far) < 0.02,
			"the dragged edge moves, the other stays (%s)" % q["size"])
		doc.undo(doc.scope_of(id))
		check((BoxShape.pose(doc, id)["size"] as Vector2).is_equal_approx(Vector2(100, 60)), "one undo step")
		from = map.world_to_screen(BoxShape.point(p, Vector2(1, 1)))
		drag(map, from, from + map.world_to_screen(Document.rot(Vector2(-20, 10), k[1])) - map.world_to_screen(Vector2.ZERO))
		check((BoxShape.pose(doc, id)["size"] as Vector2).is_equal_approx(Vector2(80, 70)), "a corner moves both sides (%s)" % BoxShape.pose(doc, id)["size"])
		doc.remove_entity(id)


func drag(map: MapView, from: Vector2, to: Vector2) -> void:
	for k in 4:
		var e: InputEvent
		if k in [0, 3]:
			var b := InputEventMouseButton.new()
			b.button_index = MOUSE_BUTTON_LEFT
			b.pressed = k == 0
			b.position = from if k == 0 else to
			e = b
		else:
			var m := InputEventMouseMotion.new()
			m.position = from.lerp(to, k / 2.0)
			m.button_mask = MOUSE_BUTTON_MASK_LEFT
			e = m
		map._gui_input(e)


func test_geometry(s: Dictionary) -> void:
	print("footprint")
	var doc: Document = s["ctx"].doc
	var o: Vector2 = s["o"]
	var id := add_box(s, Vector2(1500, 2700), 300.0, Vector2(200, 60))
	var r := WaterCheck.rect(doc, id)
	check(r.position.is_equal_approx(o + Vector2(1400, 2670)) and r.size.is_equal_approx(Vector2(200, 60)), "rect %s" % r)
	doc.set_property(id, "yaw", 90.0, false)
	r = WaterCheck.rect(doc, id)
	check(r.size.is_equal_approx(Vector2(60, 200)), "yaw 90 swaps the sides (%s)" % r.size)
	check(is_equal_approx(WaterCheck.surface(doc, id), HeightField.SEA + 300.0), "surface = pos y (world)")
	doc.remove_entity(id)


func test_checks(s: Dictionary) -> void:
	print("ground checks (the builder's)")
	var doc: Document = s["ctx"].doc
	var probe: GroundProbe = (s["panel"] as BrushPanel).water.probe
	var o: Vector2 = s["o"]
	var g := probe.height(o + Vector2(1500, 2700))
	check(not is_nan(g) and absf(g - HeightField.SEA - 252.8) < 1.0, "ground probe from the build: %.1f m" % (g - HeightField.SEA))
	check(is_nan(probe.height(o + Vector2(-500, -500))), "outside the island: unknown")
	var ground := func(w: Vector2) -> float: return probe.height(w)
	var high := add_box(s, Vector2(1500, 2700), 300.0)
	var res := WaterCheck.check(doc, high, ground)
	check(res["low_share"] > 0.99 and (res["low_points"] as PackedVector2Array).size() > 200 and (res["warnings"] as Array).size() == 1
		and "mid-air" in str(res["warnings"][0]), "water above all the rim: 'ends in mid-air' (%d %%)" % roundi(100 * res["low_share"]))
	var low := add_box(s, Vector2(1500, 2700), 150.0)
	res = WaterCheck.check(doc, low, ground)
	check(res["buried"] and res["low_share"] == 0.0 and "everywhere" in str(res["warnings"]), "water under all the ground: buried")
	doc.set_property(low, "depth", 1.0, false)
	doc.set_property(low, "pos", [1500.0, HeightField.SEA + 240.0, 2700.0], false)
	res = WaterCheck.check(doc, low, ground)
	check(res["below_bottom"] and not res["buried"], "a 1 m deep box over a deeper bed: 'below the box bottom'")
	s["high"] = high
	s["low"] = low


func test_level_tool(s: Dictionary) -> void:
	print("water-level tool")
	var map: MapView = s["map"]
	var doc: Document = s["ctx"].doc
	var probe: GroundProbe = (s["panel"] as BrushPanel).water.probe
	var o: Vector2 = s["o"]
	var id: String = s["high"]
	map.selection.set_single(id)
	check(map.tools.set_tool_by_id("water_level"), "started")
	var t := map.tools.active as WaterLevelTool
	t.target = id
	var at := o + Vector2(1450, 2650)
	var e := InputEventMouseButton.new()
	e.button_index = MOUSE_BUTTON_LEFT
	e.pressed = true
	e.position = map.world_to_screen(at)
	map._gui_input(e)
	var want := probe.height(at) + WaterCheck.LEVEL_ABOVE_GROUND
	check(absf(WaterCheck.surface(doc, id) - want) < 0.02, "a click sets the water %.1f m above the ground there (%s)" % [WaterCheck.LEVEL_ABOVE_GROUND, t.last_info])
	check(map.tools.active == map.tools.select, "back to Select after the click")
	doc.undo(doc.scope_of(id))
	check(is_equal_approx(WaterCheck.surface(doc, id), HeightField.SEA + 300.0), "one undo puts the level back")
	doc.redo(doc.scope_of(id))
	t.target = id
	check(not t.apply(doc, o + Vector2(-800, -800)) and "unknown" in t.last_info, "unknown ground: no change, says why")


func test_section(s: Dictionary) -> void:
	print("Inspector section")
	var doc: Document = s["ctx"].doc
	var id: String = s["low"]
	doc.set_property(id, "depth", 80.0, false)
	doc.set_property(id, "pos", [1500.0, HeightField.SEA + 300.0, 2700.0], false)
	var sec := WaterSection.build(null, doc, id) as WaterSection
	root.add_child(sec)
	check("mid-air" in sec._status.text and not sec._lower.disabled, "shows the rim warning: %s" % sec._status.text.left(60))
	check(not sec._pick.disabled, "Pick level on map is enabled (the map's tools are there)")
	sec.lower_to_rim()
	var probe: GroundProbe = (s["panel"] as BrushPanel).water.probe
	var res := WaterCheck.check(doc, id, func(w: Vector2) -> float: return probe.height(w))
	# on this slope the lowest rim point is the lowest ground: the lowered box is buried, which the section then says
	check(res["low_share"] == 0.0 and not "mid-air" in sec._status.text, "Lower to the rim: no mid-air water (%s)" % sec._status.text.left(50))
	doc.undo(doc.scope_of(id))
	sec.refresh()
	check("mid-air" in sec._status.text, "undo: the warning is back")
	sec.pick_level()
	var map: MapView = s["map"]
	check(map.tools.active is WaterLevelTool and (map.tools.active as WaterLevelTool).target == id, "Pick level on map starts the tool for this box")
	map.tools.reset()
	sec.queue_free()


func test_draw_and_pick(s: Dictionary) -> void:
	print("map: outline, pick")
	var map: MapView = s["map"]
	var wl: WaterLayer = (s["panel"] as BrushPanel).water
	var id: String = s["low"]
	var r := WaterCheck.rect(map.doc, id)
	var edge := map.world_to_screen(Vector2(r.position.x, r.get_center().y))
	check(wl.pick(map, edge) in [id, s["high"]], "the outline picks the box (two boxes share it here)")
	check(wl.pick(map, map.world_to_screen(r.get_center())) == "", "the inside does not (things in the lake stay clickable)")
	check(map.pick(edge) in [id, s["high"]], "the map's pick finds it through the layer")
	map.queue_redraw()
	check(wl.check(map, id)["low_share"] > 0.9, "the layer's cached check follows the document")


func test_status_bar() -> void:
	print("status bar: ground under the cursor")
	var shell: Control = (load("res://main.tscn") as PackedScene).instantiate()
	root.add_child(shell)
	await process_frame
	await process_frame
	var ctx: EditorContext = shell.ctx
	ctx.project["build"] = ws.path_join("build/verify_n")
	var map: MapView = shell.map
	var lid: String = ctx.doc.ids_of_kind("layer")[0] if not ctx.doc.ids_of_kind("layer").is_empty() else ""
	if lid == "":
		print("  skip: the editor opened no project")
		shell.queue_free()
		return
	var o := Document.xz(ctx.doc.get_entity(lid).props["origin"])
	map.focus_rect(Rect2(o + Vector2(1300, 2500), Vector2(400, 400)))
	var ev := InputEventMouseMotion.new()
	ev.position = map.world_to_screen(o + Vector2(1500, 2700))
	map._gui_input(ev)
	var t: String = ctx.shell.cursor_label.text
	check(t.begins_with("X ") and "ground" in t, "the status bar: %s" % t)
	shell.queue_free()
