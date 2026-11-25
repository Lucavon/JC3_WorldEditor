extends SceneTree
## PZ tests: zones (audio, detail, wave area) drawn as polygons with the Add tool. Click corners, a click on the first corner / Enter / double
## click closes, Esc cancels, Backspace drops the last corner, a crossing outline is placed and marked (R3-f), one undo step; the Add palette starts the
## outline tool for zone kinds (with the "Draw the outline" box) and the old circle click when the box is off. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_pz_tests.gd

var fails := 0
var checks := 0
var doc: Document
var map: MapView
var origin: Vector2
const S := "layer:ent_island"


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
	await test_draw()
	await test_cancel_and_back()
	await test_palette()
	test_helpers()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func fresh() -> void:
	if map != null:
		map.queue_free()
		await process_frame
	doc = StubProjectLoader.new().make_test_project()
	origin = doc.world_pos("ent_island")
	doc.dirty = false
	map = MapView.new()
	map.size = Vector2(1200, 900)
	root.add_child(map)
	map.setup(doc)
	map.focus_rect(Rect2(origin - Vector2(20, 20), Vector2(500, 400)))
	await process_frame


func sp(x: float, z: float) -> Vector2:
	return map.world_to_screen(origin + Vector2(x, z))


func click(pos: Vector2, double := false) -> void:
	var b := InputEventMouseButton.new()
	b.button_index = MOUSE_BUTTON_LEFT
	b.pressed = true
	b.double_click = double
	b.position = pos
	map._gui_input(b)
	b.pressed = false
	b.double_click = false
	map._gui_input(b)


func key(code: Key) -> void:
	var k := InputEventKey.new()
	k.keycode = code
	k.pressed = true
	map._gui_input(k)


func start_draw(kind: String) -> DrawCurveTool:
	var t := PlacementTool.make(doc, kind, {}, "", true)
	map.set_tool(t)
	return t as DrawCurveTool


func test_draw() -> void:
	print("PZ: draw a detail zone outline")
	await fresh()
	var t := start_draw("detail_zone")
	check(t is DrawCurveTool and t.polygon, "a zone kind with the polygon flag gets the curve tool in polygon mode")
	check(not (PlacementTool.make(doc, "detail_zone", {}, "") is DrawCurveTool), "without the flag it is still the one-click circle tool")
	check(not (PlacementTool.make(doc, "prop", {"asset": "x"}, "", true) is DrawCurveTool), "the flag changes nothing for other kinds")
	var before := doc.history(S).undo_steps.size()
	var n := doc.entities.size()
	click(sp(100, 100))
	click(sp(300, 100))
	check(t.points.size() == 2, "two clicks, two corners")
	key(KEY_ENTER)
	check(doc.entities.size() == n and map.tool == t, "Enter with two corners adds nothing and stays in the tool")
	click(sp(300, 300))
	click(sp(100, 300))
	check(t.points.size() == 4, "four corners")
	click(sp(101, 101))  # on the first corner: closes
	check(doc.entities.size() == n + 1 and map.tools.is_default(), "a click on the first corner closes it, adds one zone and ends the tool")
	var id_: String = map.selection.primary
	check(doc.get_entity(id_).kind == "detail_zone", "the new zone is selected")
	check(str(doc.get_prop(id_, "shape")) == "polygon", "its shape is polygon")
	var pts: Array = doc.get_prop(id_, "points")
	check(pts.size() == 4, "four points kept (the closing click adds none)")
	var off: Vector2 = doc.world_xf(doc.get_entity(id_).parent)[0]
	var w := Vector2(float(pts[0][0]), float(pts[0][2])) + off
	check(w.distance_to(origin + Vector2(100, 100)) < 2.0, "the first point is where it was clicked, in the layer's frame")
	check(not doc.get_entity(id_).props.has("radius") and not doc.get_entity(id_).props.has("size"), "no radius / size next to a polygon")
	check(Curves.is_polygon(doc, id_) and ShapeHandles.editable(doc, id_), "it is a polygon the vertex handles edit")
	check(doc.history(S).undo_steps.size() == before + 1, "one undo step")
	doc.undo(S)
	check(doc.entities.size() == n, "undo removes the whole zone")
	doc.redo(S)
	check(doc.has_entity(id_) and (doc.get_prop(id_, "points") as Array).size() == 4, "redo brings it back with its corners")
	# double click closes, a wave area as well, and a click on the first corner of a triangle too
	var t2 := start_draw("water_area")
	click(sp(50, 50))
	click(sp(250, 60))
	click(sp(150, 250))
	click(sp(150, 250), true)  # (the engine sends the first press as a plain click, the second as the double click)
	check(map.tools.is_default() and doc.ids_of_kind("water_area").size() == 1, "double click on the third corner closes a wave area")
	var wa: String = doc.ids_of_kind("water_area")[0]
	check((doc.get_prop(wa, "points") as Array).size() == 3 and str(doc.get_prop(wa, "shape")) == "polygon", "a triangle is enough")
	check(float(doc.get_prop(wa, "waves")) > 0.0, "the wave area keeps its required default (waves)")
	var t3 := start_draw("detail_zone")
	click(sp(50, 50))
	click(sp(250, 60))
	click(sp(150, 250))
	click(sp(51, 51))
	check(doc.ids_of_kind("detail_zone").size() == 2, "the first-corner click closes a triangle")
	check(t2 != null and t3 != null, "tools were made")


func test_cancel_and_back() -> void:
	print("PZ: Esc, Backspace, a crossing outline")
	await fresh()
	var n := doc.entities.size()
	var t := start_draw("detail_zone")
	click(sp(100, 100))
	click(sp(300, 100))
	click(sp(300, 300))
	key(KEY_BACKSPACE)
	check(t.points.size() == 2, "Backspace drops the last corner")
	click(sp(300, 300))
	click(sp(100, 300))
	key(KEY_ESCAPE)
	check(doc.entities.size() == n and map.tools.is_default() and t.points.is_empty(), "Esc cancels: nothing added, the corners are gone")
	# a bow tie crosses itself
	var t2 := start_draw("detail_zone")
	click(sp(100, 100))
	click(sp(300, 300))
	click(sp(300, 100))
	click(sp(100, 300))
	key(KEY_ENTER)
	var crossed: Array = doc.ids_of_kind("detail_zone").filter(func(i: String) -> bool: return SchemaRules.crosses_itself(doc.get_entity(i).props.get("points", [])))
	check(doc.entities.size() == n + 1 and map.tools.is_default() and crossed.size() == 1,
		"R3-f: a crossing outline is placed (and marked by detail_zone.points.no_self_cross), not refused")
	doc.undo(map.undo_scope())
	check(doc.entities.size() == n, "one undo step takes it away")
	map.set_tool(null)
	# a thin, flat outline has no area: placed and marked too
	var t3 := start_draw("detail_zone")
	click(sp(100, 100))
	click(sp(200, 100))
	click(sp(300, 100))
	key(KEY_ENTER)
	check(doc.entities.size() == n + 1 and map.tools.is_default(), "three points on a line: placed, marked (no area)")
	doc.undo(map.undo_scope())
	map.set_tool(null)
	# the audio zone needs terrain.audio auto on the layer
	var t4 := start_draw("audio_zone")
	click(sp(100, 100))
	click(sp(300, 100))
	click(sp(200, 300))
	key(KEY_ENTER)
	check(doc.ids_of_kind("audio_zone").size() == 1 and map.tools.is_default(),
		"an audio zone without terrain.audio auto is drawn anyway (R3: placed, then marked; never refused)")
	var az: Array = doc.ids_of_kind("audio_zone")
	check(not az.is_empty() and SchemaRules.holds(doc, az[0], {"layer_prop_is_not": {"terrain.audio": "auto"}}),
		"...and the condition of its rule audio_zone.needs_terrain_audio holds (the layer is not auto)")


func test_palette() -> void:
	print("PZ: the Add palette")
	await fresh()
	var pal := AssetsPanel.new()
	root.add_child(pal)
	pal.setup(doc, map, "")
	check(str(pal.place_props.value_or_default("outline")) == "outline" and not pal.place_row_shown("outline"), "the outline box is on by default and hidden until a zone kind is picked")
	pal.start("water_area")
	check(map.tool is DrawCurveTool and (map.tool as DrawCurveTool).polygon, "Wave area starts the outline tool")
	check(pal.place_row_shown("outline"), "...and shows the 'Draw the outline' box")
	pal.place_props.apply("outline", "round")
	check(map.tool is PlaceTool, "unticking it switches to the one-click circle")
	pal.place_props.apply("outline", "outline")
	check(map.tool is DrawCurveTool, "ticking it again draws outlines")
	click(sp(80, 80))
	click(sp(280, 80))
	click(sp(180, 280))
	key(KEY_ENTER)
	check(doc.ids_of_kind("water_area").size() == 1 and map.tools.is_default() and not pal.place_row_shown("outline"), "the zone is added, the tool and the box go away")
	pal.start("road")
	check(not pal.place_row_shown("outline"), "other kinds do not show the box")
	pal.stop()
	pal.start("detail_zone")
	check(map.tool is DrawCurveTool and (map.tool as DrawCurveTool).polygon and pal.place_row_shown("outline"), "Detail zone as well")
	pal.stop()
	check(map.tools.is_default() and not pal.place_row_shown("outline"), "Stop ends it and hides the box")
	pal.queue_free()


func test_helpers() -> void:
	print("PZ: helpers")
	check(Placement.has_polygon_mode("audio_zone") and Placement.has_polygon_mode("detail_zone") and Placement.has_polygon_mode("water_area"), "audio, detail and wave areas have a polygon mode")
	check(not Placement.has_polygon_mode("region") and not Placement.has_polygon_mode("traffic_zone") and not Placement.has_polygon_mode("road"), "regions (always polygons), traffic zones and roads do not")
	check(Placement.min_points("detail_zone", Placement.closed_for("detail_zone", false)) == 3, "a zone outline needs three corners")
	check(SchemaRules.crosses_itself([[0, 0], [10, 10], [10, 0], [0, 10]]), "a bow tie crosses itself (R3-f: the schema rule no_self_cross)")
	check(not SchemaRules.crosses_itself([[0, 0], [10, 0], [10, 10], [0, 10]]), "a square does not")
	check(SchemaRules.crosses_itself([[0, 0], [5, 0], [10, 0]]), "a line has no area")
