extends SceneTree
## M1 tests: the Ground brush (core/channels/surface_channel.gd, ui/panels/ground_options.gd, the paint overlay in
## ui/map/layers/brush_layer.gd, TileStroke over several stores). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_m1_tests.gd
## Exit code 0 = all passed. Writes only build/m1b_test/ (a copy of hm_island's project files). The map is driven through
## MapView._gui_input with real mouse / key events.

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
	tmp = ws.path_join("build/m1b_test")
	var proj := copy_project()
	var s := scene(proj)
	await process_frame
	test_layers(s)
	test_paint(s)
	test_two_layers(s)
	test_pick_and_keys(s)
	test_overlay(s)
	test_save(s, proj)
	test_delete_undo(s)
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func copy_project() -> String:
	var src := ws.path_join("projects/hm_island.jc3proj")
	var dst := tmp.path_join("proj.jc3proj")
	_rmtree(dst)
	for rel in ["project.json", "layers/island/layer.json", "layers/island/entities.json", "layers/island/heightmap.png"]:
		DirAccess.make_dir_recursive_absolute(dst.path_join(rel).get_base_dir())
		DirAccess.copy_absolute(src.path_join(rel), dst.path_join(rel))
	return dst


func _rmtree(d: String) -> void:
	if not DirAccess.dir_exists_absolute(d):
		return
	for f in DirAccess.get_files_at(d):
		DirAccess.remove_absolute(d.path_join(f))
	for sub in DirAccess.get_directories_at(d):
		_rmtree(d.path_join(sub))
	DirAccess.remove_absolute(d)


func scene(proj: String) -> Dictionary:
	var ctx := EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(proj)
	ctx.shortcuts = Shortcuts.new()
	ctx.project = {"dir": proj, "build": tmp.path_join("no_build")}
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(ctx.doc, ctx)
	var panel := BrushPanel.new()
	panel.cfg_path = tmp.path_join("ui.cfg")
	panel.install(ctx)
	root.add_child(panel)
	var lid: String = ctx.doc.ids_of_kind("layer")[0]
	var o := Document.xz(ctx.doc.get_entity(lid).props["origin"])
	map.focus_rect(Rect2(o + Vector2(1000, 1000), Vector2(1000, 800)))
	panel.set_active("ground")
	map.tools.set_tool_by_id("paint")  # UI-4: the Paint mode's Paint tool
	return {"ctx": ctx, "map": map, "panel": panel, "o": o, "lid": lid}


func mouse(map: MapView, w: Vector2, pressed = null, mods: Dictionary = {}) -> void:
	var e: InputEvent
	if pressed == null:
		e = InputEventMouseMotion.new()
	else:
		e = InputEventMouseButton.new()
		e.button_index = MOUSE_BUTTON_LEFT
		e.pressed = pressed
	e.position = map.world_to_screen(w)
	e.shift_pressed = mods.get("shift", false)
	e.ctrl_pressed = mods.get("ctrl", false)
	e.alt_pressed = mods.get("alt", false)
	map._gui_input(e)


func drag(map: MapView, path: Array, mods: Dictionary = {}) -> void:
	mouse(map, path[0], null, mods)
	mouse(map, path[0], true, mods)
	for i in range(1, path.size()):
		mouse(map, path[i], null, mods)
	mouse(map, path[path.size() - 1], false, mods)


func key(map: MapView, code: Key) -> void:
	var e := InputEventKey.new()
	e.keycode = code
	e.pressed = true
	map._gui_input(e)


func sc(s: Dictionary) -> SurfaceChannel:
	return (s["panel"] as BrushPanel).channel("ground") as SurfaceChannel


func test_layers(s: Dictionary) -> void:
	print("ground layers")
	var p: BrushPanel = s["panel"]
	var ll: Node = p.tool_panel.find_child("layer_list", true, false)  # UI-5: the Paint tool's Layers section
	check(ll != null and ll.layer_ids().is_empty() and ll.empty.visible, "Paint mode starts with no layer (the list says what to do)")
	mouse(s["map"], s["o"] + Vector2(1300, 1300), true)
	mouse(s["map"], s["o"] + Vector2(1300, 1300), false)
	check("layer first" in p.info() and sc(s).store_of("x").tiles.is_empty(), "painting without a layer says what to do")
	var pid := sc(s).add_layer("oak_forest")
	p.data_sets._changed()
	ll = p.tool_panel.find_child("layer_list", true, false)
	var e: Entity = s["ctx"].doc.get_entity(pid)
	check(e != null and e.kind == "paint_layer" and e.parent == s["lid"] and e.props["look"] == "oak_forest", "Add = a paint_layer entity under the island")
	check(ll.layer_ids() == [pid] and sc(s).active == pid, "listed and active")
	var grows := str(p.data_sets.paint_info.get_value("grows"))
	check("oaks" in grows, "what grows: %s" % grows.left(60))


func test_paint(s: Dictionary) -> void:
	print("paint / erase")
	var c := sc(s)
	var b: Brush = s["panel"].brush
	b.radius = 40.0
	b.strength = 0.4
	b.falloff = 0.0
	var o: Vector2 = s["o"]
	var scope: String = s["ctx"].doc.scope_of(s["lid"])
	for i in 3:
		drag(s["map"], [o + Vector2(1300, 1300), o + Vector2(1320, 1300)])
	var st := c.store_of(c.active)
	var v := st.sample(st.node_of(o + Vector2(1310, 1300)))
	check(v > 120.0 and v < 255.0, "painted to %d of 255" % v)
	check(st.tiles.keys() == [Vector2i(2, 2)], "exactly the tile under the stroke (%s)" % [st.tiles.keys()])
	check(st.sample(st.node_of(o + Vector2(1300, 1400))) == 0.0, "nothing outside")
	check(s["ctx"].doc.can_undo(scope), "a stroke is an undo step")
	s["ctx"].doc.undo(scope)
	var v2 := st.sample(st.node_of(o + Vector2(1310, 1300)))
	check(v2 < v and v2 > 0.0, "undo takes back one stroke (%d -> %d)" % [v, v2])
	s["ctx"].doc.redo(scope)
	drag(s["map"], [o + Vector2(1310, 1300)], {"shift": true})
	check(st.sample(st.node_of(o + Vector2(1310, 1300))) < v, "Shift erases")
	b.strength = 1.0
	for i in 6:
		drag(s["map"], [o + Vector2(1300, 1300), o + Vector2(1320, 1300)])


func test_two_layers(s: Dictionary) -> void:
	print("layers share the ground (sum <= 255)")
	var c := sc(s)
	var first := c.active
	var second := c.add_layer("bare_rock")
	var o: Vector2 = s["o"]
	for i in 6:
		drag(s["map"], [o + Vector2(1300, 1300), o + Vector2(1320, 1300)])
	var a := c.store_of(first).sample(c.store_of(first).node_of(o + Vector2(1310, 1300)))
	var b := c.store_of(second).sample(c.store_of(second).node_of(o + Vector2(1310, 1300)))
	check(b > 150.0 and a + b <= 255.0, "painting rock scaled the forest down (forest %d + rock %d <= 255)" % [a, b])
	var scope: String = s["ctx"].doc.scope_of(s["lid"])
	s["ctx"].doc.undo(scope)
	var a2 := c.store_of(first).sample(c.store_of(first).node_of(o + Vector2(1310, 1300)))
	check(a2 >= a, "one undo step restores both layers (forest back to %d)" % a2)
	s["ctx"].doc.redo(scope)
	check(c.readout(o + Vector2(1310, 1300)).contains("%"), "readout: %s" % c.readout(o + Vector2(1310, 1300)))


func test_pick_and_keys(s: Dictionary) -> void:
	print("Alt+click, 1-9")
	var c := sc(s)
	var ls := c.paint_layers()
	key(s["map"], KEY_1)
	check(c.active == ls[0], "1 selects the first layer")
	key(s["map"], KEY_2)
	check(c.active == ls[1], "2 the second")
	key(s["map"], KEY_1)
	mouse(s["map"], s["o"] + Vector2(1310, 1300), true, {"alt": true})
	mouse(s["map"], s["o"] + Vector2(1310, 1300), false, {"alt": true})
	check(c.active == ls[1], "Alt+click picks the dominant layer there (rock)")


func test_overlay(s: Dictionary) -> void:
	print("paint overlay")
	var c := sc(s)
	var st := c.store_of(c.active)
	var tex := BrushLayer._paint_texture(st, Vector2i(2, 2), null)
	var img := tex.get_image()
	var p := Vector2i(int((1310 - 1024) / 4.0), int((1300 - 1024) / 4.0))
	check(img.get_width() == BrushLayer.PAINT_RES and img.get_pixel(p.x, p.y).a > 0.5 and img.get_pixel(5, 5).a == 0.0,
		"white with alpha = share: painted (%.2f), unpainted 0" % img.get_pixel(p.x, p.y).a)
	check(SurfaceChannel.color_of(s["ctx"].doc, c.active, SurfaceChannel.looks()).is_equal_approx(Color(0.68, 0.65, 0.58)),
		"the layer's colour is its look's")


func test_save(s: Dictionary, proj: String) -> void:
	print("save")
	check(JC3ProjLoader.new().save_project(s["ctx"].doc, proj) == OK, "saved")
	var c := sc(s)
	for pid: String in c.paint_layers():
		var d := proj.path_join("layers/island/paint").path_join(pid)
		check(DirAccess.get_files_at(d) == PackedStringArray(["2_2.png"]), "%s: only the painted tile (%s)" % [pid, DirAccess.get_files_at(d)])
	var out: Array = []
	var code := OS.execute("python", ["-c", "import sys; sys.path.insert(0, r'%s'); import terrain_paint as t; e, w = t.check_tiles(sys.argv[1]); print('OK' if not e else e)" % ws.path_join("tools/re"),
		proj.path_join("layers/island/paint").path_join(c.paint_layers()[0])], out, true)
	check(code == 0 and "OK" in str(out[0]), "the builder accepts the tiles (%s)" % str(out[0]).strip_edges())
	var lj = JSON.parse_string(FileAccess.get_file_as_string(proj.path_join("layers/island/entities.json")))
	var kinds: Array = (lj["entities"] as Array).map(func(e: Dictionary) -> String: return e["kind"])
	check(kinds.count("paint_layer") == 2, "the paint layers are saved as entities")


func test_delete_undo(s: Dictionary) -> void:
	print("delete + undo")
	var c := sc(s)
	var pid := c.active
	var p: BrushPanel = s["panel"]
	s["ctx"].doc.remove_entity(pid)
	check(not c.paint_layers().has(pid) and c.active != pid, "deleted, another layer active")
	s["ctx"].doc.undo(s["ctx"].doc.scope_of(s["lid"]))
	check(c.paint_layers().has(pid) and c.store_of(pid).sample(c.store_of(pid).node_of(s["o"] + Vector2(1310, 1300))) > 0.0,
		"undo brings the layer and its paint back")
