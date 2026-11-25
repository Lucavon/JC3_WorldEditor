extends SceneTree
## C1 tests: curve point editing on the map (drag one point, Shift+click inserts / removes, one undo step each), junctions (an end of a road
## snaps onto another road's point and is written to `junctions` in the same step, a ring shows it, dragging it away drops the join, point
## indexes stay right when points are inserted / removed) and the Inspector's junction list (Re-snap / Remove) instead of the JSON row. Run
## (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_c1_tests.gd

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
	test_junction_helpers()
	await test_point_editing()
	await test_junction_drag()
	await test_reindex()
	await test_section()
	await test_inspector()
	await test_c1b()
	await test_road_red_draw()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func W(x: float, z: float) -> Vector2:
	return origin + Vector2(x, z)


func fresh() -> void:
	if map != null:
		map.queue_free()
		await process_frame
	doc = StubProjectLoader.new().make_test_project()
	origin = doc.world_pos("ent_island")
	doc.load_entity("road", "ra", "ent_island", {"name": "A", "pos": Vector2(0, 0), "closed": false,
		"points": [[0.0, 10.0, 0.0], [100.0, 12.0, 0.0], [200.0, 14.0, 0.0]]})
	doc.load_entity("road", "rb", "ent_island", {"name": "B", "pos": Vector2(0, 0), "closed": false,
		"points": [[200.0, 14.0, 100.0], [200.0, 14.0, 300.0], [400.0, 14.0, 300.0]]})
	doc.dirty = false
	map = MapView.new()
	map.size = Vector2(1200, 900)
	root.add_child(map)
	map.setup(doc)
	map.focus_rect(Rect2(W(-20, -20), Vector2(460, 340)))
	await process_frame


func pts_of(id: String) -> Array:
	return doc.get_prop(id, "points")


func sp(x: float, z: float) -> Vector2:
	return map.world_to_screen(W(x, z))


func mouse(pos: Vector2, pressed: bool, shift := false) -> void:
	var b := InputEventMouseButton.new()
	b.button_index = MOUSE_BUTTON_LEFT
	b.pressed = pressed
	b.position = pos
	b.shift_pressed = shift
	map._gui_input(b)


func move(pos: Vector2) -> void:
	var m := InputEventMouseMotion.new()
	m.position = pos
	m.button_mask = MOUSE_BUTTON_MASK_LEFT
	map._gui_input(m)


func drag(from: Vector2, to: Vector2) -> void:
	mouse(from, true)
	move(from.lerp(to, 0.5))
	move(to)
	mouse(to, false)


func test_junction_helpers() -> void:
	print("C1: the Junctions helpers")
	var list := [{"at": "start", "to": {"road": "X", "point": 1}}]
	var nl := Junctions.with_end(list, "end", {"road": "Y", "point": 0}, 4)
	check(nl.size() == 2 and nl[1]["at"] == "end", "an end gets its entry")
	check(Junctions.with_end(nl, "end", {"road": "Z", "point": 2}, 4).size() == 2, "...replacing the one it had")
	check(Junctions.without_end(nl, "start", 4).size() == 1, "removed by end")
	check(Junctions.index_of("end", 4) == 3 and Junctions.index_of(2.0, 4) == 2 and Junctions.index_of(9, 4) == -1 and Junctions.index_of("start", 4) == 0, "end names and numbers are indexes")
	check(Junctions.without([1, 2, 3], 1) == [1, 3], "without(k)")


func test_point_editing() -> void:
	print("C1: handles on a selected curve")
	await fresh()
	map.selection.set_single("ra")
	check(ShapeHandles.editable(doc, "ra") and ShapeHandles.min_points(doc, "ra") == 2, "a road is editable, 2 points stay")
	var before := doc.history(S).undo_steps.size()
	drag(sp(100, 0), sp(100, 40))
	var p := pts_of("ra")
	check(p.size() == 3 and absf(float(p[1][2]) - 40.0) < 1.0 and absf(float(p[1][0]) - 100.0) < 1.0 and is_equal_approx(float(p[1][1]), 12.0), "dragging a point moves that point, its height stays")
	check(is_equal_approx(float(p[0][2]), 0.0) and is_equal_approx(float(p[2][2]), 0.0), "the other points stay (the road does not move as a whole)")
	check(Schemas.same(doc.get_prop("ra", "pos"), Vector2(0, 0)), "the road's own position is unchanged")
	check(doc.history(S).undo_steps.size() == before + 1, "one undo step")
	doc.undo(S)
	check(Schemas.same(pts_of("ra")[1], [100.0, 12.0, 0.0]), "undo puts the point back")
	# Shift+click on a segment inserts a point (height in between)
	mouse(sp(50, 0), true, true)
	mouse(sp(50, 0), false, true)
	p = pts_of("ra")
	check(p.size() == 4 and absf(float(p[1][0]) - 50.0) < 1.0 and is_equal_approx(float(p[1][1]), 11.0), "Shift+click on a segment inserts a point, at the middle height")
	check(doc.history(S).undo_steps.size() == before + 1, "...as one undo step")
	# Shift+click on a point removes it
	mouse(sp(50, 0), true, true)
	mouse(sp(50, 0), false, true)
	check(pts_of("ra").size() == 3, "Shift+click on a point removes it")
	mouse(sp(100, 0), true, true)
	mouse(sp(100, 0), false, true)
	check(pts_of("ra").size() == 2, "down to the minimum")
	mouse(sp(200, 0), true, true)
	mouse(sp(200, 0), false, true)
	check(pts_of("ra").size() == 2, "...and no further")
	# other curve kinds
	doc.load_entity("river", "rv", "ent_island", {"name": "rv", "pos": Vector2(0, 0), "points": [[0.0, 5.0, 200.0], [50.0, 5.0, 220.0], [100.0, 5.0, 200.0]]})
	map.selection.set_single("rv")
	check(ShapeHandles.editable(doc, "rv"), "a river too")
	map.queue_redraw()
	await process_frame


func test_junction_drag() -> void:
	print("C1: an end snaps onto another road and joins it")
	await fresh()
	map.selection.set_single("ra")
	var steps := doc.history(S).undo_steps.size()
	# drag A's end (200, 0) near B's first point (200, 100): within 12 px
	var target := sp(200, 100) + Vector2(6, 4)
	mouse(sp(200, 0), true)
	move(sp(200, 40))
	move(target)
	check(map.handles.snap_ring != Vector2.INF and map.handles.snap_ring.is_equal_approx(W(200, 100)), "the ring shows where it will join")
	mouse(target, false)
	check(map.handles.snap_ring == Vector2.INF, "the ring is gone after the drop")
	var end_ = pts_of("ra")[2]
	check(absf(float(end_[0]) - 200.0) < 0.02 and absf(float(end_[2]) - 100.0) < 0.02, "the end landed on B's point")
	var j: Array = doc.get_prop("ra", "junctions")
	check(j.size() == 1 and j[0]["at"] == "end" and j[0]["to"]["road"] == "B" and j[0]["to"]["point"] == 0, "the join is written in the editor's exact form: " + str(j))
	check(doc.history(S).undo_steps.size() == steps + 1, "ONE undo step for the point and the join")
	doc.undo(S)
	check(Schemas.same(pts_of("ra")[2], [200.0, 14.0, 0.0]) and doc.get_prop("ra", "junctions") is Absent, "undo takes both back")
	doc.redo(S)
	# drag it away: the join goes
	var steps2 := doc.history(S).undo_steps.size()
	drag(sp(200, 100), sp(260, 60))
	check(doc.get_prop("ra", "junctions") is Absent, "dragged away: the join is dropped")
	check(doc.history(S).undo_steps.size() == steps2 + 1, "...in the same step as the move")
	# a middle point never joins
	map.selection.set_single("ra")
	drag(sp(100, 0), sp(200, 100) + Vector2(2, 2))
	check(doc.get_prop("ra", "junctions") is Absent, "a middle point does not join")
	# a closed road has no ends
	doc.set_property("ra", "closed", true, false)
	check(not map.handles.is_joinable_end("ra", 0, 3), "a closed road has no ends to join")
	# the ring while drawing
	var d := Junctions.candidate_in(doc, "road", "ent_island", "ra", W(202, 101), map.world_to_screen)
	check(d.get("name") == "B" and d.get("point") == 0, "a road being drawn finds B's point under the cursor: " + str(d))
	check(Junctions.candidate_in(doc, "rail", "ent_island", "", W(202, 101), map.world_to_screen).is_empty(), "only roads join roads")


func test_reindex() -> void:
	print("C1: junction indexes follow inserted / removed points")
	await fresh()
	doc.set_property("ra", "junctions", [{"at": "end", "to": {"road": "B", "point": 1}}], false)
	map.selection.set_single("rb")
	# insert in B between its points 0 and 1: the joined point 1 becomes 2
	mouse(sp(200, 200), true, true)
	mouse(sp(200, 200), false, true)
	check(pts_of("rb").size() == 4 and doc.get_prop("ra", "junctions")[0]["to"]["point"] == 2, "an insert before the joined point moves the index up")
	var steps_after := doc.history(S).undo_steps.size()
	doc.undo(S)
	check(pts_of("rb").size() == 3 and doc.get_prop("ra", "junctions")[0]["to"]["point"] == 1, "one undo restores the points and the index")
	doc.redo(S)
	# remove B's first point: the joined point goes 2 -> 1
	mouse(sp(200, 100), true, true)
	mouse(sp(200, 100), false, true)
	check(pts_of("rb").size() == 3 and doc.get_prop("ra", "junctions")[0]["to"]["point"] == 1, "removing an earlier point moves it down")
	# remove the joined point itself: the join goes
	doc.set_property("rb", "points", [[200.0, 14.0, 100.0], [200.0, 14.0, 300.0], [400.0, 14.0, 300.0], [500.0, 14.0, 300.0]], false)
	doc.set_property("ra", "junctions", [{"at": "end", "to": {"road": "B", "point": 1}}], false)
	map.selection.set_single("rb")
	mouse(sp(200, 300), true, true)
	mouse(sp(200, 300), false, true)
	check(doc.get_prop("ra", "junctions") is Absent, "removing the joined point drops the join")
	check(steps_after > 0, "(steps counted)")


func test_section() -> void:
	print("C1: the Inspector's junction list")
	await fresh()
	doc.set_property("ra", "junctions", [{"at": "end", "to": {"road": "B", "point": 0}}, {"at": "start", "to": {"vanilla": "ABCD1234", "end": "start"}}], false)
	var sec := JunctionSection.build(null, doc, "ra") as JunctionSection
	root.add_child(sec)
	await process_frame
	var labels := []
	for n in sec.find_children("*", "Label", true, false):
		labels.append((n as Label).text)
	check(labels.any(func(t): return "joins road B, point 0" in t) and labels.any(func(t): return "vanilla" in t), "one line per join, in words: " + str(labels))
	var buttons := sec.find_children("*", "Button", true, false)
	var snaps := buttons.filter(func(b): return b.text == "Re-snap")
	check(snaps.size() == 2 and not snaps[0].disabled and snaps[1].disabled, "Re-snap works for a road in this project, not for a vanilla target")
	# B moves: the end is off its target; Re-snap puts it back
	doc.set_property("rb", "points", [[230.0, 14.0, 120.0], [200.0, 14.0, 300.0], [400.0, 14.0, 300.0]], false)
	var n0 := doc.history(S).undo_steps.size()
	sec.resnap(0)
	var e = pts_of("ra")[2]
	check(absf(float(e[0]) - 230.0) < 0.02 and absf(float(e[2]) - 120.0) < 0.02 and is_equal_approx(float(e[1]), 14.0), "Re-snap moves the end onto B's point (height kept)")
	check(doc.history(S).undo_steps.size() == n0 + 1, "one undo step")
	sec.remove(0)
	var l: Array = doc.get_prop("ra", "junctions")
	check(l.size() == 1 and l[0]["at"] == "start", "Remove drops that join only")
	sec.remove(0)
	check(doc.get_prop("ra", "junctions") is Absent, "the last one removes the key")
	sec.refresh()  # (in the Inspector the panel calls refresh() on every change)
	await process_frame
	check(sec.find_children("*", "Label", true, false).any(func(n): return (n as Label).text.begins_with("No joins")), "an empty list says how to join")
	sec.queue_free()


func test_inspector() -> void:
	print("C1: a road in the Inspector")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 6:
		await process_frame
	var d: Document = main.doc
	var roads: Array = d.ids_of_kind("road")
	if roads.is_empty():
		check(false, "the project has no road")
		host.queue_free()
		return
	main.map.selection.set_single(roads[0])
	await process_frame
	var pn: PropertyPanel = main.inspector.panel
	check(pn.sections.any(func(s): return s is JunctionSection), "the road's Inspector has the junction list")
	check(pn.editors.has("junctions") and pn.advanced_box.is_ancestor_of(pn.editors["junctions"]), "the raw junctions row moved to Advanced")
	host.queue_free()
	await process_frame


func test_c1b() -> void:
	print("C1b: road width, the builder's road check, area polygons")
	await fresh()
	check(RoadPreview.width_of(doc, "ra") == 6.0, "a road without a preset: the default width")
	doc.set_property("ra", "half_width", 5.0, false)
	check(RoadPreview.width_of(doc, "ra") == 10.0, "half_width wins")
	doc.set_property("ra", "width_scale", 1.5, false)
	check(RoadPreview.width_of(doc, "ra") == 10.0 and RoadPreview._metres_in("Asphalt 1 Lane (dirt road, 6 m, 2 lanes)") == 6.0, "the preset's width is read from its label")
	doc.set_property("ra", "half_width", Absent.instance, false)
	check(is_equal_approx(RoadPreview.width_of(doc, "ra"), 9.0), "no half_width: preset width x width_scale")
	# S2: what the build refuses comes from the builder (core/road_check.gd; the deeper tests are run_s2_tests.gd). The old cross-slope guess is gone.
	check(not RoadPreview.new().has_method("bad_stretches"), "no cross-slope guess in the preview any more")
	var rc := RoadCheck.parse('{"ok": false, "errors": 1, "warnings": 0, "roads": 1, "issues": [{"severity": "error", "rule": "FLAT", "kind": "road", "entity": "ra", "name": "ra", "msg": "m", "pos": [70, 0], "runs": [[[60, 0], [64, 0]]], "segments": [0], "nodes": [0, 1], "also": false}]}')
	check(rc != null and not rc.ok and rc.bad_nodes("ra") == [0, 1], "the builder's answer is read: nodes 0 and 1 of the road are bad")
	check(rc.bad_runs("ra").size() == 1 and rc.has_errors("ra") and not rc.has_errors("nobody"), "...with its red stretch")
	check(RoadCheck.parse("no json here") == null, "no answer = null")
	# an audio zone with a polygon is edited like a border
	doc.load_entity("audio_zone", "az", "ent_island", {"name": "az", "pos": Vector2(0, 0), "shape": "polygon", "points": [[0.0, 0.0, 200.0], [60.0, 0.0, 200.0], [60.0, 0.0, 260.0]]})
	map.selection.set_single("az")
	check(Curves.is_polygon(doc, "az") and ShapeHandles.editable(doc, "az") and ShapeHandles.min_points(doc, "az") == 3, "an audio zone with points is a polygon, 3 points stay")
	drag(sp(60, 200), sp(80, 210))
	check(absf(float(pts_of("az")[1][0]) - 80.0) < 1.0 and absf(float(pts_of("az")[1][2]) - 210.0) < 1.0, "its corner drags")
	mouse(sp(70, 230), true, true)
	mouse(sp(70, 230), false, true)
	check(pts_of("az").size() == 4, "Shift+click on an edge inserts a corner")
	doc.load_entity("audio_zone", "az2", "ent_island", {"name": "box", "pos": Vector2(0, 0), "size": Vector2(10, 10)})
	check(not Curves.is_polygon(doc, "az2"), "a zone without points is a box, no polygon")
	doc.set_property("az", "shape", "circle", false)
	check(not Curves.is_polygon(doc, "az") and not ShapeHandles.editable(doc, "az"), "shape circle: stale points are not an outline")
	# choosing the shape "polygon" starts from the circle / box outline
	doc.load_entity("audio_zone", "az3", "ent_island", {"name": "round", "pos": Vector2(0, 0), "shape": "circle", "radius": 40.0})
	var n0: int = doc.history(S).undo_steps.size()
	doc.set_property("az3", "shape", "polygon", false)
	check(Curves.is_polygon(doc, "az3") and pts_of("az3").size() == 12, "polygon from a circle: 12 corners at the radius")
	check(absf(Vector2(float(pts_of("az3")[0][0]), float(pts_of("az3")[0][2])).length() - 40.0) < 0.1, "...40 m out")
	doc.undo(S)
	doc.undo(S)
	check(not doc.get_prop("az3", "points") is Array and str(doc.get_prop("az3", "shape")) == "circle" and doc.history(S).undo_steps.size() == n0, "two undo steps take it back to the circle")
	doc.load_entity("audio_zone", "az4", "ent_island", {"name": "bx", "pos": Vector2(0, 0), "shape": "box", "size": Vector2(20, 10)})
	doc.set_property("az4", "shape", "polygon", false)
	check(pts_of("az4").size() == 4 and absf(float(pts_of("az4")[1][0]) - 10.0) < 0.01 and absf(float(pts_of("az4")[1][2]) + 5.0) < 0.01, "polygon from a box: its 4 corners")
	map.queue_redraw()
	await process_frame


## A 2x2 float32 .npy (numpy format 1.0): row 0 = the layer's far +Z edge.
func write_npy(path: String, vals: Array) -> void:
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	var header := "{'descr': '<f4', 'fortran_order': False, 'shape': (2, 2), }"
	while (10 + header.length() + 1) % 64 != 0:
		header += " "
	header += "\n"
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_buffer(PackedByteArray([0x93]) + "NUMPY".to_ascii_buffer() + PackedByteArray([1, 0, header.length() & 255, header.length() >> 8]))
	f.store_buffer(header.to_ascii_buffer())
	for v: float in vals:
		f.store_float(v)
	f.close()


func test_road_red_draw() -> void:
	print("S2: a road with a failing stretch draws red nodes and a visible red mark (layer draw, answer from a fixture)")
	await fresh()
	var layer := RoadCheckLayer.new()
	layer.auto = false
	layer.attach(map)
	map.add_layer(layer)
	map.selection.set_single("rb")
	# the builder's answer for road B: a 1-sample stretch near its 2nd point (an invisible 4 m mark before S2) and its nodes 1, 2
	var w := W(200, 280)
	layer.model = RoadCheck.parse('{"ok": false, "errors": 1, "issues": [{"severity": "error", "rule": "FLAT", "kind": "road", "entity": "rb", "name": "B", "msg": "not flat across", "pos": [%f, %f], "runs": [[[%f, %f]]], "segments": [1], "nodes": [1, 2], "also": false}]}' % [w.x, w.y, w.x, w.y], layer.current_sig())
	map.queue_redraw()
	await process_frame
	await process_frame
	check(not layer.stale() and layer.model.bad_nodes("rb") == [1, 2], "the answer fits the roads: nodes 1 and 2 are red")
	check(layer.node_colour("rb", 1, Color.WHITE).r > 0.9 and layer.node_colour("rb", 1, Color.WHITE).g < 0.3 and layer.node_colour("rb", 0, Color.WHITE) == Color.WHITE, "the selected road's handle on a bad node is red, the others stay")
	var sl := RoadCheck.screen_run(layer.model.bad_runs("rb")[0], map.world_to_screen, RoadCheckLayer.MIN_RUN_PX)
	check(sl.size() == 2 and sl[0].distance_to(sl[1]) >= RoadCheckLayer.MIN_RUN_PX - 0.01, "a one-sample stretch is drawn at least %d px long" % int(RoadCheckLayer.MIN_RUN_PX))
	map.scale_px = map.min_scale()  # the whole world on screen: still that long
	var far := RoadCheck.screen_run(layer.model.bad_runs("rb")[0], map.world_to_screen, RoadCheckLayer.MIN_RUN_PX)
	check(far[0].distance_to(far[1]) >= RoadCheckLayer.MIN_RUN_PX - 0.01, "...and at the smallest zoom")
	check(layer.model.text_at(doc, w + Vector2(1, 0), 3.0).contains("not flat across") and layer.model.text_at(doc, W(0, 0), 3.0) == "", "hover text: the message on the mark, nothing elsewhere")
	map.scale_px = 1.0
	layer._on_cursor(w)
	check(map.tooltip_text.contains("FLAT"), "the map's tooltip carries the rule and the build's message")
	doc.set_property("rb", "segments", 4, false)
	check(layer.stale(), "an edit makes the answer stale (faded marks until the builder answers)")
