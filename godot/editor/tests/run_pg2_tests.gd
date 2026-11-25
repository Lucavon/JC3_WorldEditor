extends SceneTree
## PG2 tests: ONE rule for "where Play puts me" (PlayFlow.target_of / BuildPlay.play_target): a curve at the point nearest the map view
## centre looking along it, an area at its centroid, a point entity in front of it facing it, nothing selected = the middle of the map view;
## the log pane opens at a third of the map and the map re-centres on the target; a new project is framed on its whole island.
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_pg2_tests.gd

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
	test_targets()
	await test_scene()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_targets() -> void:
	print("PG2: the target of a selection")
	var doc: Document = StubProjectLoader.new().make_test_project()
	var o: Vector2 = doc.world_pos("ent_island")
	doc.load_entity("road", "ent_r", "ent_island", {"name": "Road R", "pos": Vector3(0, 0, 0), "closed": false, "points": [[100, 0, 100], [100, 0, 500], [400, 0, 500]]})
	var first := PlayFlow.target_of(doc, "ent_r")
	check(first["pos"] == o + Vector2(100, 100) and "first point" in first["what"], "no view centre: the first point")
	var near := PlayFlow.target_of(doc, "ent_r", o + Vector2(390, 480))
	check(near["pos"] == o + Vector2(400, 500) and "point 3 of the selected road Road R" in near["what"], "the point nearest the view centre: " + near["what"])
	check(absf(float(near["heading"]) - 90.0) < 0.2, "at the last point it looks along the line (east = 90): %s" % near["heading"])
	var mid := PlayFlow.target_of(doc, "ent_r", o + Vector2(110, 400))
	check(mid["pos"] == o + Vector2(100, 500) and absf(float(mid["heading"]) - 90.0) < 0.2 and "point 2" in mid["what"], "point 2 faces the next point (south then east: heading %s)" % mid["heading"])
	doc.load_entity("region", "ent_rg", "ent_island", {"name": "Reg", "pos": Vector3(0, 0, 0), "points": [[0, 0, 0], [200, 0, 0], [200, 0, 100], [0, 0, 100]]})
	var rg := PlayFlow.target_of(doc, "ent_rg", Vector2(5000, 5000))
	check((rg["pos"] as Vector2).is_equal_approx(o + Vector2(100, 50)) and "centre" in rg["what"], "a region: its centroid, whatever the view")
	var church := PlayFlow.target_of(doc, "ent_church")
	var cp := doc.world_pos("ent_church")
	check((church["pos"] as Vector2).is_equal_approx(cp + Vector2(0, 60)) and church["heading"] == 0.0 and "facing it" in church["what"], "a building: 60 m south of it, facing north at it: " + church["what"])
	doc.load_entity("prop", "ent_p", "ent_island", {"name": "Rock", "pos": Vector3(10, 0, 10)})
	var prop := PlayFlow.target_of(doc, "ent_p")
	check((prop["pos"] as Vector2).is_equal_approx(doc.world_pos("ent_p") + Vector2(0, 8)), "a prop: 8 m in front (the minimum)")
	check(PlayFlow.nearest_point(PackedVector2Array([Vector2(0, 0), Vector2(10, 0), Vector2(20, 0)]), Vector2(14, 3)) == 1, "nearest_point")


func test_scene() -> void:
	print("PG2: the pane, the framing, the status")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	Engine.set_meta("jc3_layout_path", OS.get_temp_dir().path_join("jc3_pg2_no_layout.cfg"))  # not the user's saved drawer height
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 8:
		await process_frame
	var bp: BuildPlay = main.build_play
	var map: MapView = main.map
	# nothing selected: the map centre
	map.selection.set_single("")
	map.center = Vector2(-9000, 5000)
	var t := bp.play_target()
	check(t["pos"] == map.center and "middle of the map view" in t["what"], "nothing selected: the middle of the map view: " + t["what"])
	# a road selected: nearest to the view centre
	var roads: Array = bp.doc.ids_of_kind("road")
	if not roads.is_empty():
		map.selection.set_single(roads[0])
		var pts := Curves.world_points(bp.doc, roads[0])
		map.center = pts[pts.size() - 1] + Vector2(3, 3)
		t = bp.play_target()
		check(t["pos"] == pts[pts.size() - 1] and "point %d" % pts.size() in t["what"], "a road: the point nearest the view: " + t["what"])
	# UI-2: the Output opens in the drawer under the map (its height is the drawer's, 30 % by default) and the map re-centres on the target
	var h0 := map.size.y
	bp._ctx = {"target": {"pos": Vector2(-8888, 4444), "heading": 0.0, "what": "x"}}
	bp._show_log(true)
	for i in 3:
		await process_frame
	check(main.shell.is_slot_visible("drawer") and main.shell.current_tab("drawer") == "log" and map.size.y < h0 and map.size.y > h0 * 0.5,
		"the Output opens in the drawer, the map keeps most of its height: %d of %d px" % [int(map.size.y), int(h0)])
	for i in 4:
		await process_frame
	check(map.center.is_equal_approx(Vector2(-8888, 4444)), "the map re-centres on the target when the pane opens")
	map.center = Vector2.ZERO
	bp._show_log(true)
	for i in 4:
		await process_frame
	check(map.center == Vector2.ZERO, "an already open pane does not move the map again")
	check(bp.log_pane.text.visible, "the full output is the tab's content (no Full log toggle)")
	bp._show_log(false)
	check(not main.shell.is_slot_visible("drawer"), "Show Output again closes the drawer")
	# a new project is framed on its whole island
	var layers: Array = main.doc.ids_of_kind("layer")
	main.doc.get_entity(layers[0]).props["terrain"] = {"cells": [2, 3]}
	main._focus_first_layer()
	var o: Vector2 = main.doc.world_pos(layers[0])
	check(map.center.is_equal_approx(o + Vector2(4096.0, 6144.0)), "a 2 x 3 cell island is framed as a whole: centre %s" % str(map.center))
	main.queue_free()
	host.queue_free()
	await process_frame
