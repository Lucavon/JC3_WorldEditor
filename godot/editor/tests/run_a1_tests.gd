extends SceneTree
## A1 tests: map tools / tool manager / layers, the Selection service, drag threshold, F framing, curves picked by their line, Esc back
## to Select, Ctrl+A / Ctrl+Shift+A, and the layering rule (core/* never names a ui/* class). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_a1_tests.gd
## Exit code 0 = all passed. Never saves a project.

var fails := 0
var checks := 0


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
	test_selection_service()
	test_layers_and_pick()
	test_drag_threshold()
	test_frame_selection()
	test_curve_pick_and_anchor()
	test_tools_and_escape()
	test_select_all()
	test_layering_rule()
	test_file_sizes()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


class DummyTool extends MapTool:
	var activated := 0
	var deactivated := 0

	func _init(p_id: String = "dummy") -> void:
		id = p_id

	func activate(_map: MapView) -> void:
		activated += 1

	func deactivate(_map: MapView) -> void:
		deactivated += 1


class TopLayer extends MapLayer:
	func _init() -> void:
		id = "top"
		z = 100

	func pick(_map: MapView, _screen: Vector2) -> String:
		return "ent_lamp"


func make_map() -> Array:
	var doc: Document = StubProjectLoader.new().make_test_project()
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(doc)
	map.focus_rect(Rect2(Vector2(-12288, 4096) + Vector2(400, 700), Vector2(1200, 960)))
	return [doc, map]


func mouse(map: MapView, pos: Vector2, pressed: bool, double := false) -> void:
	var b := InputEventMouseButton.new()
	b.button_index = MOUSE_BUTTON_LEFT
	b.pressed = pressed
	b.double_click = double
	b.position = pos
	map._gui_input(b)


func motion(map: MapView, pos: Vector2) -> void:
	var m := InputEventMouseMotion.new()
	m.position = pos
	m.button_mask = MOUSE_BUTTON_MASK_LEFT
	map._gui_input(m)


func key(map: MapView, text: String) -> void:
	var p := Shortcuts.parse(text)
	var e := InputEventKey.new()
	e.keycode = p["keycode"]
	e.ctrl_pressed = p["ctrl"]
	e.shift_pressed = p["shift"]
	e.pressed = true
	map._gui_input(e)


# ---------------------------------------------------------------------------------------------

func test_selection_service() -> void:
	print("A1: the Selection service")
	var doc: Document = StubProjectLoader.new().make_test_project()
	doc.load_entity("prop", "ent_chair", "ent_church", {"name": "chair", "pos": Vector3(1, 0, 1)})
	var s := Selection.new()
	s.bind(doc)
	var seen := []
	s.changed.connect(func(p: String, ids: Array) -> void: seen.append([p, ids.duplicate()]))
	var bus_ids := []
	doc.bus.selection_changed.connect(func(i: String) -> void: bus_ids.append(i))
	s.set_single("ent_church")
	check(s.primary == "ent_church" and s.ids == ["ent_church"] and seen.size() == 1, "set_single: primary + one id + changed")
	check(bus_ids == ["ent_church"], "the bus still hears the primary (compatibility signal)")
	s.set_many(["ent_house1", "ent_church", "ent_house1"])
	check(s.ids == ["ent_house1", "ent_church"] and s.primary == "ent_house1", "set_many drops duplicates; the first is the primary")
	s.set_many(["ent_house1", "ent_church"], "ent_church")
	check(s.primary == "ent_church", "set_many keeps a named primary")
	check(s.toggle("ent_lamp") and s.primary == "ent_lamp" and s.size() == 3, "toggle adds and makes it the primary")
	check(not s.toggle("ent_lamp") and s.primary == "ent_church" and s.size() == 2, "toggle removes; the last picked becomes primary")
	s.set_single("ent_church")
	s.set_many(["ent_church", "ent_chair", "ent_house1"])
	check(s.roots(doc) == ["ent_church", "ent_house1"], "roots: a child whose parent is selected is not a root")
	s.set_many(["ent_island", "ent_house1"])
	check(s.roots(doc) == ["ent_house1"], "roots: layers are left out of a multi-selection")
	s.set_single("ent_island")
	check(s.roots(doc) == ["ent_island"], "roots: a lone layer stays")
	s.set_many(["ent_church", "ent_house1"])
	s.set_primary("ent_house1")
	check(s.primary == "ent_house1" and s.size() == 2, "set_primary inside a multi-selection keeps it")
	s.set_primary("ent_lamp")
	check(s.ids == ["ent_lamp"], "set_primary on an unselected id selects only that")
	s.set_many(["ent_church", "ent_house1"])
	doc.remove_entity("ent_church")
	check(s.ids == ["ent_house1"] and s.primary == "ent_house1", "a removed entity leaves the selection; the primary moves on")
	bus_ids.clear()
	doc.bus.selection_changed.emit("ent_lamp")
	check(s.primary == "ent_lamp" and s.ids == ["ent_lamp"] and bus_ids == ["ent_lamp"], "an id announced on the bus from outside is taken over (no echo)")
	s.clear()
	check(s.primary == "" and s.is_empty(), "clear")
	var s2 := Selection.new()
	s2.bind(doc)
	s2.bind(doc)  # twice: still one connection
	var n := [0]
	s2.changed.connect(func(_p, _i) -> void: n[0] += 1)
	s2.set_single("ent_lamp")
	check(n[0] == 1, "bind is idempotent")


func test_layers_and_pick() -> void:
	print("A1: layers and picking")
	var m := make_map()
	var map: MapView = m[1]
	var zs: Array = map.layers.map(func(l: MapLayer) -> int: return l.z)
	var sorted := zs.duplicate()
	sorted.sort()
	check(zs == sorted and map.layers[0].id == "world" and map.layers.back().id == "labels", "layers are in z order, world first and labels last: " + str(map.layers.map(func(l): return l.id)))
	var p := map.world_to_screen(m[0].world_pos("ent_church"))
	check(map.pick(p) != "", "an entity marker is picked at its screen position")
	map.add_layer(TopLayer.new())
	check(map.pick(p) == "ent_lamp" and map.pick_hit(p)["layer"] is TopLayer and map.layers.back().id == "top", "pick asks the layers from the top: the highest z with a hit wins")
	map.layer("top").visible = false
	check(map.pick(p) != "ent_lamp", "a hidden layer is not asked")
	check(map.layer("entities") != null and map.layer("nope") == null, "layer(id)")
	var toggles: Array = map.layers.filter(func(l: MapLayer) -> bool: return l.toggle_label() != "").map(func(l: MapLayer) -> String: return l.toggle_label())
	check(toggles.size() >= 3, "layers offer View > Map layers toggles: " + str(toggles))
	map.queue_free()


func test_drag_threshold() -> void:
	print("A1: a press must move 4 px before it drags")
	var m := make_map()
	var doc: Document = m[0]
	var map: MapView = m[1]
	var p := map.world_to_screen(doc.world_pos("ent_house1"))
	var pos0: Vector3 = doc.get_entity("ent_house1").props["pos"]
	mouse(map, p, true)
	check(map.selected == "ent_house1", "the press selects")
	motion(map, p + Vector2(2, 1))
	motion(map, p + Vector2(3, 0))
	check((doc.get_entity("ent_house1").props["pos"] as Vector3) == pos0, "2-3 px of wobble does not move it")
	mouse(map, p + Vector2(3, 0), false)
	check(not doc.can_undo("layer:ent_island"), "a click (and a nudge under 4 px) creates no undo step")
	mouse(map, p, true)
	motion(map, p + Vector2(10, 0))
	var moved: Vector3 = doc.get_entity("ent_house1").props["pos"]
	check(moved != pos0, "10 px drags")
	var want: float = pos0.x + 10.0 / map.scale_px
	check(absf(moved.x - want) < 0.5, "it moves by the mouse delta, not to the cursor (grab offset kept): dx %.2f m, wanted %.2f" % [moved.x - pos0.x, want - pos0.x])
	motion(map, p + Vector2(30, 0))
	mouse(map, p + Vector2(30, 0), false)
	check(doc.undo("layer:ent_island") and (doc.get_entity("ent_house1").props["pos"] as Vector3).is_equal_approx(pos0), "the whole drag is one undo step")
	# box select needs the threshold too
	mouse(map, Vector2(20, 20), true)
	motion(map, Vector2(22, 21))
	mouse(map, Vector2(22, 21), false)
	check(map.selection.is_empty(), "an empty click selects nothing")
	map.queue_free()


func test_frame_selection() -> void:
	print("A1: F frames the selection")
	var m := make_map()
	var doc: Document = m[0]
	var map: MapView = m[1]
	map.fit_world()
	check(not map.frame_selection(), "nothing selected: F does nothing")
	map.selection.set_single("ent_church")
	key(map, "F")
	var w: Vector2 = doc.world_pos("ent_church")
	check(map.center.is_equal_approx(w) and map.scale_px > 0.5, "F on one entity centres it and zooms in (%.2f px/m)" % map.scale_px)
	map.selection.set_many(["ent_church", "ent_house1"])
	map.frame_selection()
	var a := map.world_to_screen(doc.world_pos("ent_church"))
	var b := map.world_to_screen(doc.world_pos("ent_house1"))
	var view := Rect2(Vector2.ZERO, map.size)
	check(view.has_point(a) and view.has_point(b), "F on two entities shows both")
	map.queue_free()


func test_curve_pick_and_anchor() -> void:
	print("A1: roads and rails are picked by their line; the handles sit on the line")
	var m := make_map()
	var doc: Document = m[0]
	var map: MapView = m[1]
	doc.load_entity("road", "ent_r1", "ent_island", {"name": "Test road", "pos": Vector3(0, 0, 0), "closed": false,
		"points": [[100, 0, 100], [600, 0, 100], [600, 0, 500]]})
	doc.load_entity("rail", "ent_rail1", "ent_island", {"name": "Test rail", "pos": Vector3(0, 0, 0),
		"points": [[700, 0, 700], [900, 0, 700], [900, 0, 900], [700, 0, 900]]})
	var o: Vector2 = doc.world_pos("ent_island")
	map.focus_rect(Rect2(o + Vector2(0, 0), Vector2(1000, 1000)))
	var on_road := map.world_to_screen(o + Vector2(350, 100))
	check(map.pick(on_road) == "ent_r1", "a click on the road line picks the road")
	check(map.pick(on_road + Vector2(0, 5)) == "ent_r1" and map.pick(on_road + Vector2(0, 14)) != "ent_r1", "within 8 px of the line, not beyond")
	var corner := map.world_to_screen(o)
	check(map.pick(corner) != "ent_r1", "the road is not picked at its layer-corner origin")
	var closing := map.world_to_screen(o + Vector2(800, 800))
	check(map.pick(closing) == "" or map.pick(closing) != "ent_rail1", "the inside of a rail loop is not the rail")
	check(map.pick(map.world_to_screen(o + Vector2(900, 800))) == "ent_rail1", "a rail loop is picked on its edge")
	check(map.pick(map.world_to_screen(o + Vector2(800, 900))) == "ent_rail1", "also on the closing edge back to the first point")
	mouse(map, on_road, true)
	mouse(map, on_road, false)
	check(map.selected == "ent_r1", "clicking selects the road")
	var anchor := map.gizmos.anchor_screen("ent_r1")
	check(anchor.distance_to(on_road) < 2.0, "its gizmo anchor is where the line was clicked")
	check(anchor.distance_to(map.world_to_screen(doc.world_pos("ent_r1"))) > 20.0, "not at the layer corner")
	map.gizmos.anchors.erase("ent_r1")
	check(map.gizmos.anchor_world("ent_r1").is_equal_approx(o + Vector2(100, 100)), "without a click the anchor is the first point")
	check(map.gizmos.yaw_handle("ent_r1").distance_to(map.gizmos.anchor_screen("ent_r1")) <= MapGizmos.RING_R + 1.0, "the yaw handle rings the anchor")
	# a prop on the road wins over the line
	doc.load_entity("prop", "ent_p1", "ent_island", {"name": "p", "pos": Vector3(350, 0, 100)})
	check(map.pick(on_road) == "ent_p1", "a marker on the line beats the line")
	map.queue_free()


func test_tools_and_escape() -> void:
	print("A1: the tool manager")
	var m := make_map()
	var doc: Document = m[0]
	var map: MapView = m[1]
	check(map.tools.is_default() and map.tools.active_id() == "select" and map.tool is SelectTool, "Select is the default tool")
	var changes := []
	map.tools.tool_changed.connect(func(i: String) -> void: changes.append(i))
	var d := DummyTool.new()
	map.set_tool(d)
	check(map.tool == d and d.activated == 1 and changes == ["dummy"], "set_tool activates the tool and announces it")
	map.set_tool(d)
	check(d.activated == 1, "setting the active tool again does nothing")
	key(map, "Escape")
	check(map.tools.is_default() and d.deactivated == 1, "Esc that the tool does not use returns to Select (tool deactivated once)")
	check(changes == ["dummy", "select"], "tool_changed: " + str(changes))
	map.set_tool(d)
	map.set_tool(null)
	check(map.tools.is_default() and d.deactivated == 2, "set_tool(null) = Select")
	# a reused tool is connected once, however often it is activated
	var d2 := DummyTool.new("reuse")
	for i in 3:
		map.set_tool(d2)
		map.set_tool(null)
	map.set_tool(d2)
	check(d2.finished.get_connections().size() == 1, "a tool activated 3 times has one `finished` connection (%d)" % d2.finished.get_connections().size())
	d2.finished.emit()
	check(map.tools.is_default() and d2.deactivated == 4, "its finished signal returns to Select once")
	# a key per tool
	map.shortcuts.register("tool.dummy", "Dummy tool", ["B"], "map")
	map.tools.register(d)
	check(map.shortcuts.conflicts().is_empty(), "the new row conflicts with nothing")
	key(map, "B")
	check(map.tool == d, "a tool's key activates it")
	key(map, "V")
	check(map.tools.is_default(), "V returns to Select")
	# placement tools end themselves
	var t := PlacementTool.make(doc, "prop", {"asset": "x"})
	check(t is PlaceTool and PlacementTool.make(doc, "road") is DrawCurveTool, "a point kind gets a PlaceTool, a curve kind a DrawCurveTool")
	map.set_tool(t)
	key(map, "Escape")
	check(map.tools.is_default(), "Esc ends a placement tool")
	var dc := PlacementTool.make(doc, "road") as DrawCurveTool
	map.set_tool(dc)
	var o: Vector2 = doc.world_pos("ent_island")
	map.focus_rect(Rect2(o, Vector2(1000, 1000)))
	mouse(map, map.world_to_screen(o + Vector2(100, 100)), true)
	check(dc.points.size() == 1, "a click adds a curve point")
	map.set_tool(null)
	check(dc.points.is_empty() and map.tools.is_default(), "switching tools drops the half-drawn curve (nothing added)")
	map.queue_free()


func test_select_all() -> void:
	print("A1: Ctrl+A selects everything, Ctrl+Shift+A everything in view")
	var m := make_map()
	var doc: Document = m[0]
	var map: MapView = m[1]
	var all := SelectionOps.all_ids(doc)
	key(map, "Ctrl+A")
	check(map.selection.size() == all.size() and all.size() >= 5 and not map.selection.has("ent_island"), "Ctrl+A: all %d positioned entities, no layers" % all.size())
	map.focus_rect(Rect2(doc.world_pos("ent_church") - Vector2(60, 60), Vector2(120, 120)))
	key(map, "Escape")
	check(map.selection.is_empty(), "Esc deselects")
	key(map, "Ctrl+Shift+A")
	check(map.selection.size() >= 1 and map.selection.size() < all.size() and map.selection.has("ent_church"), "Ctrl+Shift+A: %d of %d in view" % [map.selection.size(), all.size()])
	map.queue_free()


func test_layering_rule() -> void:
	print("A1: core/* never names a ui/* class")
	var ui_classes := _class_names("res://ui")
	var offenders := []
	for f in _gd_files("res://core"):
		var lines := FileAccess.get_file_as_string(f).split("\n")
		for i in lines.size():
			var code := lines[i]
			var cut := code.find("#")
			if cut >= 0:
				code = code.substr(0, cut)
			for c: String in ui_classes:
				if RegEx.create_from_string("\\b" + c + "\\b").search(code):
					offenders.append("%s:%d %s" % [f.trim_prefix("res://"), i + 1, c])
	# Known, owned by other streams (editor-architecture.md §12.1): BuildRunner.workspace() in game_ini / game_link / vanilla_land / vanilla_index
	# (w-objects: use Paths.workspace()), PropertyWindow in window_manager (I1 moves the property window behind a registry).
	var allowed := ["core/game_link.gd", "core/vanilla_index.gd", "core/window_manager.gd"]
	var bad := offenders.filter(func(o: String) -> bool: return not allowed.any(func(a: String) -> bool: return o.begins_with(a)))
	check(bad.is_empty(), "no new core -> ui references (allow-listed owners aside: %d): %s" % [offenders.size() - bad.size(), str(bad)])


func test_file_sizes() -> void:
	print("A1: size budgets (roadmap 1.9)")
	var lines := FileAccess.get_file_as_string("res://ui/map_view.gd").split("\n").size()
	check(lines <= 300, "map_view.gd is camera + layers + tool manager: %d lines (<= 300)" % lines)
	for f in _gd_files("res://ui/map"):
		var n := FileAccess.get_file_as_string(f).split("\n").size()
		check(n <= 500, "%s: %d lines (<= 500)" % [f.trim_prefix("res://"), n])


func _gd_files(dir: String) -> Array:
	var out: Array = []
	var d := DirAccess.open(dir)
	if d == null:
		return out
	for n in d.get_files():
		if n.ends_with(".gd"):
			out.append(dir.path_join(n))
	for sub in d.get_directories():
		out.append_array(_gd_files(dir.path_join(sub)))
	return out


func _class_names(dir: String) -> Array:
	var out: Array = []
	var re := RegEx.create_from_string("(?m)^class_name (\\w+)")
	for f in _gd_files(dir):
		var m := re.search(FileAccess.get_file_as_string(f))
		if m:
			out.append(m.get_string(1))
	return out
