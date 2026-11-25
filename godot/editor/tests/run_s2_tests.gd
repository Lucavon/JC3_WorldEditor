extends SceneTree
## S2 tests: the editor shows what the BUILDER refuses about roads (core/road_check.gd -> tools/editor/road_check.py, ui/map/layers/road_check_layer.gd).
## Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_s2_tests.gd
## Uses a copy of projects/tb_loop.jc3proj in build/s2_gd_test/ (build.out inside it). The Python side (builder agrees, rules, rails, junctions) is
## tools/editor/test_roadcheck.py; this suite runs the real script on an UNSAVED document and checks what the map would draw.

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
	var ws := ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()
	var tmp := ws.path_join("build/s2_gd_test")
	var dst := tmp.path_join("proj.jc3proj")
	for rel in ["project.json", "layers/island/layer.json", "layers/island/entities.json", "layers/island/heightmap.png"]:
		DirAccess.make_dir_recursive_absolute(dst.path_join(rel).get_base_dir())
		DirAccess.copy_absolute(ws.path_join("projects/tb_loop.jc3proj").path_join(rel), dst.path_join(rel))
	var pj: Dictionary = JSON.parse_string(FileAccess.get_file_as_string(dst.path_join("project.json")))
	pj["build"]["out"] = tmp.path_join("out")
	var f := FileAccess.open(dst.path_join("project.json"), FileAccess.WRITE)
	f.store_string(JSON.stringify(pj))
	f.close()
	var ctx := EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(dst)
	ctx.shortcuts = Shortcuts.new()
	ctx.project = {"dir": dst, "build": tmp.path_join("out")}
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(ctx.doc, ctx)
	ctx.tools = map.tools
	ctx.selection = map.selection
	var doc := ctx.doc
	var layer := RoadCheckLayer.new(ctx)
	layer.auto = false
	layer.attach(map)
	map.add_layer(layer)
	var roads := doc.ids_of_kind("road")
	var lid: String = doc.ids_of_kind("layer")[0]
	var o := Document.xz(doc.get_entity(lid).props["origin"])
	map.focus_rect(Rect2(o + Vector2(1300, 1300), Vector2(1500, 1500)))
	await process_frame

	print("the project as it is")
	check(roads.size() == 2 and RoadCheck.has_lines(doc), "tb_loop has two roads")
	check(layer.run_now(), "the builder answers")
	check(layer.model.ok and layer.model.issues.is_empty() and layer.model.roads == 2, "nothing is refused: no red")

	print("a road across the loop at another height, no junction (unsaved)")
	doc.load_entity("road", "cross", lid, {"name": "crossing", "pos": [0.0, 0.0, 0.0], "segments": 2, "closed": false, "terrain": "graded",
		"preset": "Asphalt 2 Lanes", "shoulder": 8.0,
		"points": [[1500.0, 1060.0, 2048.0], [1550.0, 1060.0, 2048.0], [1650.0, 1060.0, 2048.0], [1700.0, 1060.0, 2048.0]]})
	var sig_before := layer.model.key
	check(layer.stale() and layer.model.key == sig_before, "the old answer is stale after the edit")
	check(layer.run_now(), "the builder answers again")
	if layer.model == null or layer.model.ok:
		print(RoadCheck.last_output.left(1500))
	var m := layer.model
	check(not layer.stale() and not m.ok and m.errors == 2, "two build errors (FLAT, WIDTH): %d" % m.errors)
	var rules := {}
	for i: Dictionary in m.issues:
		if not i["also"]:
			rules[i["rule"]] = true
	check(rules.has("FLAT") and rules.has("WIDTH"), "the rules named are the builder's own: " + str(rules.keys()))
	var loop_id := ""
	for r: String in roads:
		if doc.get_entity(r).props["name"] == "road":
			loop_id = r
	check(m.has_errors(loop_id) and m.has_errors("cross"), "both lines of the crossing are marked")
	check(not m.bad_nodes(loop_id).is_empty() and not m.bad_nodes("cross").is_empty(), "each has red nodes: %s / %s" % [str(m.bad_nodes(loop_id)), str(m.bad_nodes("cross"))])
	var runs := m.bad_runs(loop_id)
	check(not runs.is_empty() and (runs[0] as PackedVector2Array).size() >= 2, "a failing stretch with its samples")
	var mid: Vector2 = (runs[0] as PackedVector2Array)[0]
	var text := m.text_at(doc, mid, 5.0)
	check(text.contains("not flat across") and text.contains("without a junction"), "hover on it says why (the builder's message)")
	layer._on_cursor(mid)
	check(map.tooltip_text == text, "the map's tooltip is that text")
	map.selection.set_single(loop_id)
	map.queue_redraw()
	await process_frame
	await process_frame
	var bn: Array = m.bad_nodes(loop_id)
	check(layer.node_colour(loop_id, bn[0], Color.WHITE).r > 0.9 and layer.node_colour(loop_id, bn[0], Color.WHITE).g < 0.3, "the selected road's handle on that node is red")

	print("fixing it clears it")
	doc.remove_entity("cross")
	layer._sig_dirty = true
	check(layer.run_now() and layer.model.ok and layer.model.issues.is_empty(), "without the crossing: no red")
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)
